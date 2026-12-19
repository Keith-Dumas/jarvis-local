"""Public rate requests use synthetic HTTPS responses and a disposable local browser server."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import test_compute
import test_qwen_warm

from jarvis import compute_market as market
from jarvis import compute_metrics, compute_nodes

NOW = 1_800_000_000
PRICE = (
    "api.coingecko.com",
    "/api/v3/simple/price?ids=monero,solana,polygon-ecosystem-token&vs_currencies=cad&include_last_updated_at=true",
)
NETWORK = ("p2pool.io", "/api/network/stats")
REFRESH = {"action": "refresh"}
POOL_RATES = {"action": "pool-rates"}
POOL_EXPECTED = {"at": NOW, "randomx": 0.01234567, "quantus": 0.45662426}
POOL_FORMS = [b"algo=randomx&mh=1000&coin=POL", b"algo=quantus&mh=1000000&coin=POL"]
EXPECTED = {"at": NOW - 23, "price": 520.25, "network": 6.25}
PAYOUTS = {"POL": 0.08671, "SOL": 80}
WITH_PAYOUTS = dict(EXPECTED, at=NOW - 47, payouts=PAYOUTS)
PRIVATE = "private-provider-detail"


class Providers:
    def mock_pool(self):
        self.pool_clients = []
        self.pool_replies = {
            POOL_FORMS[0]: dict(
                algo="randomx", coin="POL", per_day=0.01234567, per_month=0.3703701
            ),
            POOL_FORMS[1]: dict(
                algo="quantus", coin="POL", per_day=0.45662426, per_month=13.69872782
            ),
        }

        def connect(host, **_):
            if host != "api.unmineable.com":
                return self.clients[host]
            client = Mock()
            self.pool_clients.append(client)
            reply = client.getresponse.return_value
            reply.status = 200

            def read(size):
                form = client.request.call_args.kwargs["body"]
                return json.dumps(self.pool_replies[form]).encode()[:size]

            reply.read.side_effect = read
            return client

        self.connect.side_effect = connect

    def check_pool_requests(self):
        self.assertEqual(self.connect.call_args_list, [call("api.unmineable.com", timeout=5)] * 2)
        self.assertCountEqual(
            [client.request.call_args for client in self.pool_clients],
            [
                call(
                    "POST",
                    "/v3/calculate/reward",
                    body=form,
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept": "application/json",
                        "User-Agent": "JARVIS-Compute/1",
                    },
                )
                for form in POOL_FORMS
            ],
        )
        for client in self.pool_clients:
            self.assertEqual(client.request.call_count, 1)
            client.getresponse.return_value.read.assert_called_once_with(4097)
            client.close.assert_called_once_with()

    def add_payouts(self):
        self.price["solana"] = dict(cad=PAYOUTS["SOL"], last_updated_at=NOW - 3, extra=PRIVATE)
        self.price["polygon-ecosystem-token"] = dict(cad=PAYOUTS["POL"], last_updated_at=NOW - 47)

    def mock_https(self):
        clock = self.enterContext(patch.object(market, "time"))
        clock.time.return_value = NOW
        clock.monotonic.return_value = 100
        self.clock = clock
        self.clients = {host: Mock() for host, _ in (PRICE, NETWORK)}
        self.connect = self.enterContext(
            patch.object(
                market.http.client,
                "HTTPSConnection",
                side_effect=lambda host, **_: self.clients[host],
            )
        )
        self.price = {"monero": {"cad": 520.25, "last_updated_at": NOW - 23}, "extra": PRIVATE}
        self.block = {"timestamp": NOW - 7, "difficulty": 750_000_000_000, "extra": PRIVATE}
        for (host, _), data in ((PRICE, self.price), (NETWORK, self.block)):
            reply = self.clients[host].getresponse.return_value
            reply.status = 200
            reply.read.side_effect = lambda size, data=data: json.dumps(data).encode()[:size]

    def check_only_public_requests(self):
        self.assertCountEqual(
            self.connect.call_args_list, [call(host, timeout=5) for host, _ in (PRICE, NETWORK)]
        )
        for host, path in (PRICE, NETWORK):
            client = self.clients[host]
            client.request.assert_called_once_with(
                "GET",
                path,
                headers={"Accept": "application/json", "User-Agent": "JARVIS-Compute/1"},
            )
            client.getresponse.return_value.read.assert_called_once_with(8193)
            client.close.assert_called_once_with()


class ComputeMarketTests(Providers, unittest.TestCase):
    def setUp(self):
        self.mock_https()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.quotes = market.Market(root / "compute-hub")

    def test_pool_rates_own_cooldown_and_no_disk_cache(self):
        self.mock_pool()
        with self.quotes.pool_lock, self.assertRaises(ValueError):
            self.quotes.pool_rates()
        self.connect.assert_not_called()
        quote = self.quotes.pool_rates()
        self.assertEqual(quote, POOL_EXPECTED)
        quote["quantus"] = 0
        self.clock.monotonic.return_value += 59.9
        self.clock.time.return_value += 60
        self.assertEqual(self.quotes.pool_rates(), POOL_EXPECTED)
        self.check_pool_requests()
        self.assertFalse(self.quotes.home.exists())
        self.assertEqual(self.quotes.refresh(), EXPECTED)
        self.clock.monotonic.return_value = 160
        self.assertEqual(self.quotes.pool_rates(), dict(POOL_EXPECTED, at=NOW + 60))
        self.assertEqual(self.quotes.snapshot(), EXPECTED)
        self.assertEqual(self.connect.call_count, 6)

    def test_pool_failure_discards_partial_result_and_never_serves_old_quote(self):
        self.mock_pool()
        self.assertEqual(self.quotes.pool_rates(), POOL_EXPECTED)
        self.clock.monotonic.return_value += 60
        self.pool_replies[POOL_FORMS[1]]["coin"] = PRIVATE
        for _ in range(2):
            with self.assertRaises(ValueError) as exc:
                self.quotes.pool_rates()
            self.assertNotIn(PRIVATE, str(exc.exception))
        self.assertEqual(self.connect.call_count, 4)
        self.assertFalse(self.quotes.home.exists())
        self.clock.monotonic.return_value += 60
        self.connect.side_effect = TimeoutError(PRIVATE)
        with self.assertRaises(ValueError) as exc:
            self.quotes.pool_rates()
        self.assertNotIn(PRIVATE, str(exc.exception))
        self.assertFalse(self.quotes.home.exists())

    def test_pool_rejects_redirects_invalid_units_and_malformed_responses(self):
        client = Mock()
        self.connect.side_effect = None
        self.connect.return_value = client
        reply = client.getresponse.return_value
        for status in (301, 302, 307, 308, 403, 429, 500):
            reply.status = status
            with self.subTest(status=status), self.assertRaises(ValueError):
                market._pool_rate("randomx")
        reply.read.assert_not_called()
        reply.status = 200
        valid = dict(algo="randomx", coin="POL", per_day=1, per_month=30)
        data = json.dumps(valid).encode()
        for raw in (
            b"",
            b"{}",
            b"[]",
            b"\xff",
            b'{"coin":"SOL",' + data[1:],
            data.ljust(4097),
            *(
                json.dumps(doc).encode()
                for doc in (
                    dict(valid, algo="quantus"),
                    dict(valid, coin="SOL"),
                    dict(valid, unit="MH/s"),
                    dict(valid, per_month=1),
                    {k: v for k, v in valid.items() if k != "per_day"},
                    *(
                        dict(valid, **{name: value})
                        for name in ("per_day", "per_month")
                        for value in (None, -1, 0, True, "1", float("nan"), float("inf"), 10**500)
                    ),
                )
            ),
        ):
            reply.read.return_value = raw
            with self.subTest(data=raw[:100]), self.assertRaises(ValueError):
                market._pool_rate("randomx")
        self.assertEqual(client.close.call_count, self.connect.call_count)
        reply.read.return_value = data.ljust(4096)
        self.assertEqual(market._pool_rate("randomx"), 1)
        with self.assertRaises(KeyError):
            market._pool_rate("custom")

    def test_fresh_fixed_https_reads_normalized_and_stored_privately(self):
        self.assertIsNone(self.quotes.snapshot())
        self.assertFalse(self.quotes.home.exists())
        self.connect.assert_not_called()
        self.assertEqual(self.quotes.refresh(), EXPECTED)
        self.assertEqual(self.quotes.home.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.quotes.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.quotes.file.read_bytes()), EXPECTED)
        self.assertEqual(market.Market(self.quotes.home).snapshot(), EXPECTED)
        self.assertEqual(self.quotes.refresh(), EXPECTED)
        self.check_only_public_requests()

    def test_fresh_optional_prices_are_cached_together_without_extra_requests(self):
        self.add_payouts()
        self.assertEqual(self.quotes.refresh(), WITH_PAYOUTS)
        self.assertEqual(json.loads(self.quotes.file.read_bytes()), WITH_PAYOUTS)
        self.assertEqual(market.Market(self.quotes.home).snapshot(), WITH_PAYOUTS)
        self.assertEqual(self.quotes.refresh(), WITH_PAYOUTS)
        self.check_only_public_requests()

    def test_uses_oldest_contributing_timestamp_and_bounds_for_both_optional_assets(self):
        for name in ("solana", "polygon-ecosystem-token"):
            self.add_payouts()
            self.price[name]["last_updated_at"] = NOW - 3600
            self.assertEqual(market.read_quote(), dict(WITH_PAYOUTS, at=NOW - 3600))
            self.price[name]["last_updated_at"] = NOW + 60
            self.assertEqual(market.read_quote()["payouts"], PAYOUTS)
        self.add_payouts()
        self.block["timestamp"] = NOW - 400
        self.assertEqual(market.read_quote(), dict(WITH_PAYOUTS, at=NOW - 400))
        self.price["monero"]["last_updated_at"] = NOW - 401
        self.assertEqual(market.read_quote(), dict(WITH_PAYOUTS, at=NOW - 401))

    def test_partial_or_invalid_optional_pair_keeps_fresh_xmr_quote_and_timestamp(self):
        for name in ("solana", "polygon-ecosystem-token"):
            self.add_payouts()
            del self.price[name]
            self.assertEqual(market.read_quote(), EXPECTED)
            for invalid in (
                None,
                [],
                "wrong",
                {"cad": 1},
                {"last_updated_at": NOW},
                *(
                    dict(cad=price, last_updated_at=NOW)
                    for price in (None, 0, -1, True, "0.2", 10**500, float("inf"), float("nan"))
                ),
                *(
                    dict(cad=1, last_updated_at=at)
                    for at in (NOW - 3601, NOW + 61, None, True, str(NOW), float(NOW), 10**500)
                ),
            ):
                with self.subTest(name=name, bad=invalid):
                    self.price[name] = invalid
                    self.assertEqual(market.read_quote(), EXPECTED)

    def test_successful_partial_refresh_drops_previous_payout_prices(self):
        self.add_payouts()
        self.assertEqual(self.quotes.refresh(), WITH_PAYOUTS)
        self.clock.monotonic.return_value += 61
        del self.price["solana"]
        self.assertEqual(self.quotes.refresh(), EXPECTED)
        self.assertEqual(self.quotes.snapshot(), EXPECTED)
        self.assertEqual(self.connect.call_count, 4)

    def test_read_limit_rejects_oversized_even_when_valid_json_and_closes_connection(self):
        client = self.clients[PRICE[0]]
        reply = client.getresponse.return_value
        reply.read.side_effect = None
        reply.read.return_value = b"{}" + b" " * 8190
        self.assertEqual(market.fetch(PRICE), {})
        for data in (b"{}" + b" " * 8191, b"not-json", b"", b"\xff"):
            reply.read.return_value = data
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                market.fetch(PRICE)
        self.assertEqual(reply.read.call_args_list, [call(8193)] * 5)
        self.assertEqual(client.close.call_count, 5)

    def test_no_redirects_or_failure_payloads_are_followed(self):
        client = self.clients[NETWORK[0]]
        reply = client.getresponse.return_value
        for code in (301, 302, 307, 401, 429, 500):
            reply.status = code
            with self.subTest(status=code), self.assertRaises(ValueError):
                market.fetch(NETWORK)
        self.assertEqual(self.connect.call_args_list, [call(NETWORK[0], timeout=5)] * 6)
        self.assertEqual(client.close.call_count, 6)
        reply.read.assert_not_called()

    def test_rejects_stale_future_non_integer_and_missing_timestamps_from_either_provider(self):
        for data, field in ((self.price["monero"], "last_updated_at"), (self.block, "timestamp")):
            original = data[field]
            for invalid in (NOW - 3601, NOW + 61, None, True, str(NOW), float(NOW)):
                data[field] = invalid
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                    market.read_quote()
            data[field] = NOW - 3600
            self.assertEqual(market.read_quote()["at"], NOW - 3600)
            del data[field]
            with self.assertRaises(ValueError):
                self.quotes.retry_at = 0
                self.quotes.refresh()
            data[field] = original
        self.assertFalse(self.quotes.file.exists())

    def test_invalid_prices_or_difficulties_never_mint_a_quote(self):
        for data, name, invalid in (
            (
                self.price["monero"],
                "cad",
                (0, -2, 0.009, 1_000_001, True, None, "50", float("nan"), float("inf")),
            ),
            (
                self.block,
                "difficulty",
                (0, -1, 1, 10**18, True, None, "100", 750_000_000_000.0, 10**500),
            ),
        ):
            original = data[name]
            for value in invalid:
                data[name] = value
                self.quotes.retry_at = 0
                with self.subTest(field=name, value=value), self.assertRaises(ValueError):
                    self.quotes.refresh()
                self.assertIsNone(self.quotes.snapshot())
            data[name] = original

    def test_bad_private_cache_and_symlinks_are_never_used(self):
        home, path = self.quotes.home, self.quotes.file
        home.mkdir(mode=0o700)
        path.touch(mode=0o600)
        for doc in (
            None,
            [],
            {},
            dict(EXPECTED, extra=PRIVATE),
            dict(EXPECTED, price=True),
            dict(EXPECTED, network=0),
            dict(EXPECTED, network=float("nan")),
            dict(EXPECTED, at=NOW + 61),
            dict(EXPECTED, at=True),
            dict(EXPECTED, payouts=None),
            dict(EXPECTED, payouts=[]),
            dict(EXPECTED, payouts={"SOL": 80}),
            dict(EXPECTED, payouts={"POL": 0.1}),
            dict(EXPECTED, payouts=dict(PAYOUTS, extra=PRIVATE)),
            dict(EXPECTED, payouts=dict(PAYOUTS, SOL=True)),
            dict(EXPECTED, payouts=dict(PAYOUTS, POL=0)),
            dict(EXPECTED, payouts=dict(PAYOUTS, SOL=float("inf"))),
            dict(EXPECTED, payouts=dict(PAYOUTS, POL=float("nan"))),
        ):
            path.write_text(json.dumps(doc))
            self.assertIsNone(self.quotes.snapshot())
        path.write_text(json.dumps(EXPECTED) + " " * 8192)
        self.assertIsNone(self.quotes.snapshot())
        path.write_text(json.dumps(EXPECTED))
        path.chmod(0o644)
        self.assertIsNone(self.quotes.snapshot())
        path.chmod(0o600)
        home.chmod(0o755)
        self.assertIsNone(self.quotes.snapshot())
        home.chmod(0o700)
        saved = path.with_suffix(".bak")
        path.rename(saved)
        path.symlink_to(saved)
        self.assertIsNone(self.quotes.snapshot())
        self.connect.assert_not_called()

    def test_refresh_failure_does_not_change_previous_snapshot_or_misdate_it(self):
        self.quotes.refresh()
        original = self.quotes.file.read_bytes()
        self.clock.time.return_value = NOW + 4000
        self.clock.monotonic.return_value = 4200
        self.clients[PRICE[0]].getresponse.side_effect = TimeoutError(PRIVATE)
        with self.assertRaises(ValueError) as exc:
            self.quotes.refresh()
        self.assertNotIn(PRIVATE, str(exc.exception))
        self.assertEqual(self.quotes.snapshot(), EXPECTED)
        self.assertEqual(self.quotes.file.read_bytes(), original)
        with self.assertRaises(ValueError):
            self.quotes.refresh()
        self.assertEqual(self.connect.call_count, 4)

    def test_reject_concurrent_refresh_and_throttle_empty_failure(self):
        with self.quotes.lock, self.assertRaises(ValueError):
            self.quotes.refresh()
        self.connect.assert_not_called()
        self.clients[NETWORK[0]].getresponse.side_effect = market.http.client.HTTPException(PRIVATE)
        for _ in range(2):
            with self.assertRaises(ValueError) as exc:
                self.quotes.refresh()
            self.assertNotIn(PRIVATE, str(exc.exception))
        self.assertEqual(self.connect.call_count, 2)
        self.assertIsNone(self.quotes.snapshot())
        self.clients[NETWORK[0]].getresponse.side_effect = None
        self.clock.monotonic.return_value += 61
        self.assertEqual(self.quotes.refresh(), EXPECTED)


class ComputeMarketWebTests(Providers, test_qwen_warm.WarmWebFixture):
    def setUp(self):
        self.mock_https()
        super().setUp()
        self.local = self.enterContext(
            patch.object(compute_metrics, "snapshot", return_value=test_compute.SAMPLE)
        )
        self.remote = self.enterContext(
            patch.object(
                compute_nodes, "exchange", return_value=({"telemetry": test_compute.SAMPLE}, 0, 0)
            )
        )
        self.hub = self.root / "compute-hub"

    def test_pool_rates_require_explicit_action_and_browser_auth(self):
        self.mock_pool()
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer " + self.app.agent_token},
            {"Origin": "https://other.invalid"},
        ):
            self.assertEqual(self.request("/api/compute/market", POOL_RATES, headers)[0], 403)
        for extra in (dict(coin="POL"), dict(mh=1000), dict(address="test"), dict(algo="quantus")):
            self.api("compute/market", dict(POOL_RATES, **extra), 400)
        self.api("compute/market?device=unused", POOL_RATES, 400)
        self.api("compute", POOL_RATES, 400)
        self.connect.assert_not_called()
        self.assertEqual(self.api("compute/market", POOL_RATES), POOL_EXPECTED)
        self.assertEqual(self.api("compute/market", POOL_RATES), POOL_EXPECTED)
        self.local.assert_not_called()
        self.remote.assert_not_called()
        self.check_pool_requests()
        self.assertIsNone(self.api("compute")["market"])
        self.assertEqual(self.api("compute/market", REFRESH), EXPECTED)
        self.assertEqual(self.connect.call_count, 4)

    def test_market_requires_browser_token_and_same_origin(self):
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer wrong"},
            {"Authorization": "Bearer " + self.app.agent_token},
            {"Origin": "https://other.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            with self.subTest(headers=list(headers)):
                self.assertEqual(self.request("/api/compute/market", REFRESH, headers)[0], 403)
        self.connect.assert_not_called()
        self.local.assert_not_called()
        self.remote.assert_not_called()
        self.assertFalse(self.hub.exists())

    def test_market_is_a_strict_post_only_action(self):
        for data in (
            None,
            {},
            {"action": "Refresh"},
            {"action": "quote"},
            {"action": None},
            {"action": []},
            dict(REFRESH, device="cedar"),
            dict(REFRESH, url="https://example.invalid"),
            dict(REFRESH, token="untrusted"),
        ):
            with self.subTest(data=data):
                self.api("compute/market", data, 400)
        self.api("compute/market?key=unused", REFRESH, 400)
        self.api("compute/market?key=unused", status=400)
        self.api("compute", REFRESH, 400)
        self.local.assert_not_called()
        self.remote.assert_not_called()
        self.connect.assert_not_called()

    def test_only_explicit_refresh_accesses_public_providers_and_never_sends_local_details(self):
        self.add_payouts()
        item = test_compute.add_worker(self.hub)
        self.assertIsNone(self.api("compute")["market"])
        self.assertIsNone(self.api("compute", test_compute.PAUSE)["market"])
        self.assertIsNone(self.api("compute", test_compute.RESUME)["market"])
        self.connect.assert_not_called()
        self.local.reset_mock()
        self.remote.reset_mock()
        reply = self.api("compute/market", REFRESH)
        self.assertEqual(reply, WITH_PAYOUTS)
        self.local.assert_not_called()
        self.remote.assert_not_called()
        view = self.api("compute")
        self.assertEqual(view["market"], WITH_PAYOUTS)
        self.assertEqual(self.api("compute/market", REFRESH), WITH_PAYOUTS)
        self.check_only_public_requests()
        public = json.dumps([reply, view]) + repr(self.connect.call_args_list)
        for secret in (
            self.app.token,
            self.app.agent_token,
            item["target"],
            item["token"],
            str(self.hub),
            PRIVATE,
        ):
            self.assertNotIn(secret, public)

    def test_stale_refresh_is_rejected_and_cached_time_is_preserved(self):
        self.assertEqual(self.api("compute/market", REFRESH), EXPECTED)
        self.clock.monotonic.return_value += 61
        self.block["timestamp"] = NOW - 3601
        self.price["monero"]["cad"] = 600
        error = self.api("compute/market", REFRESH, 400)
        self.assertNotIn(PRIVATE, json.dumps(error))
        self.assertEqual(self.api("compute")["market"], EXPECTED)
        self.assertEqual(self.connect.call_count, 4)
