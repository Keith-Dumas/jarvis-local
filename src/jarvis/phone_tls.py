"""OnDevice uses a self-signed identity. Pin the DER SubjectPublicKeyInfo.

A preview uses only a TLS handshake. It cannot enroll a device, send HTTP
headers or supply a pin to a later request without explicit user confirmation.
"""

import base64
import binascii
import hashlib
import hmac
import re
import socket
import ssl
import subprocess
import time

from .phone_usb import open_usb


class PairingError(ValueError):
    """Identity or authentication changed. Stop automatic retries."""


def validate_pin(pin):
    if not isinstance(pin, str) or not re.fullmatch(r"sha256//[A-Za-z0-9+/]{43}=", pin):
        raise ValueError("Compare the TLS public-key pin in OnDevice before connecting.")


def public_key_pin(der):
    # Use the system X.509 parser, never a network-supplied command or path.
    # x509 -pubkey emits the complete SPKI including its algorithm identifier.
    if not der or len(der) > 65536:
        raise PairingError("Invalid iPhone certificate.")
    try:
        output = subprocess.run(
            ["/usr/bin/openssl", "x509", "-inform", "DER", "-noout", "-dates", "-pubkey"],
            input=der,
            capture_output=True,
            check=True,
            timeout=2,
            env={"LC_ALL": "C", "OPENSSL_CONF": "/dev/null"},
        ).stdout
        fields = dict(
            line.split(b"=", 1) for line in output.splitlines() if line.startswith(b"not")
        )
        start = ssl.cert_time_to_seconds(fields[b"notBefore"].decode("ascii"))
        end = ssl.cert_time_to_seconds(fields[b"notAfter"].decode("ascii"))
        payload = output.split(b"-----BEGIN PUBLIC KEY-----", 1)[1].split(
            b"-----END PUBLIC KEY-----", 1
        )[0]
        spki = base64.b64decode(b"".join(payload.split()), validate=True)
        if not spki:
            raise ValueError
    except (
        KeyError,
        IndexError,
        ValueError,
        OverflowError,
        binascii.Error,
        OSError,
        subprocess.SubprocessError,
    ):
        raise PairingError(
            "Cannot check the iPhone certificate. Check OpenSSL on this laptop."
        ) from None
    if not start <= time.time() <= end:
        raise PairingError("The certificate is outside its valid dates. Check both device clocks.")
    return "sha256//" + base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")


def handshake(raw):
    # There is no public CA or DNS name. The sole trust anchor is the
    # independently verified OnDevice SPKI pin, checked on every connection.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    raw.settimeout(5)
    try:
        tls = context.wrap_socket(raw)
    except OSError:
        raw.close()
        raise ValueError("HTTPS handshake failed. Check OnDevice’s server and port.") from None
    try:
        return tls, public_key_pin(tls.getpeercert(binary_form=True))
    except BaseException:
        tls.close()
        raise


def verified_socket(raw, expected):
    validate_pin(expected)
    tls, observed = handshake(raw)
    if not hmac.compare_digest(expected, observed):
        tls.close()
        raise PairingError("The iPhone TLS pin changed. Compare it again before reconnecting.")
    return tls


def preview(config):
    """Only called after strict literal private address and port validation."""
    try:
        if config["transport"] == "usb":
            raw = open_usb(config["port"], 5)
        else:
            raw = socket.create_connection((config["address"], config["port"]), timeout=5)
        with raw:
            tls, observed = handshake(raw)
            with tls:
                return {"tls_pin": observed, "protocol": tls.version()}
    except OSError:
        raise ValueError(
            "No answer from OnDevice. Check the address, port and Local Network permission. "
            "Keep Local API Server in front on the unlocked phone."
        ) from None
