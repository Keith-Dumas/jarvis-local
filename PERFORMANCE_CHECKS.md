# JARVIS 2.4.1 performance checks

The newer [model integration tests](MODEL_PERFORMANCE.md) also include
timed replies from a local Qwen 4 runner.

The following checks measure local software on synthetic inputs. They measure
the work around a language model. They do not measure generated tokens per
second, time to first token or response quality. Timings vary with power
mode, storage, temperature, background work and browser versions.

| Test | Previous | Updated | Result |
| --- | ---: | ---: | ---: |
| Nearby messages within a linked project | 212.063 ms | 0.951 ms | 223× faster |
| Observed project senders | 90.995 ms | 1.996 ms | 45.6× faster |
| Load an 80-message history page | 12.983 ms | 1.112 ms | 11.7× faster |
| Search a common word inside one export | 53.995 ms | 4.762 ms | 11.3× faster |
| Search within a project | Timed out | 115.209 ms | Completed |
| Unfiltered common-word search | 2.67 ms | 2.70 ms | Essentially unchanged |
| Save 1,000 new records and write mirrors | 79.258 ms | 62.427 ms | 1.27× faster |
| Repeat an import batch of 1,000 records | 19.438 ms | 10.355 ms | 1.88× faster |
| Compare 7,000 stored vectors of 768 dimensions | 438.170 ms | 257.289 ms | 1.70× faster |
| Render 576 lines across 192 browser updates | 464 ms | 33 ms | 14.1× faster |
| Append 50 turns with 5,000 rows already loaded | 22.7 ms | 2.2 ms | 10.3× faster |
| Render one burst of 2,048 updates | 8.7 ms | 8.9 ms | Essentially unchanged |

The library checks used three paired rounds with the middle order reversed.
The fixture contained 50,000 messages, 50,000 searchable chunks and 50,000
chat turns. Query results were compared by digest wherever the original
query completed. The vector check used a fixed synthetic query embedding.
An additional smaller run caught a regression for medium-size sender lists.
Only very small indexed scopes now take the direct per-document shortcut.
In a separate concurrent test a sender page in a 5,000-row library took
10.39 ms before and 11.12 ms after. The equivalent 50,000-row test took
33.59 ms before and 8.13 ms after. These two measurements used a different
load from the table.

The browser measurements used seven alternating runs in Chromium. The
same CSS, markup and synthetic events were used for both scripts. The
multiline case forces updates to measure browser layout work separately
from the single burst. The benchmark checks wrapping, text and copy results.

## Interface transfers

For 21 HTTP requests the original build sent 719,154 bytes of response
bodies. With the added guide, the new build sends 734,929 bytes uncompressed,
230,348 bytes when compressed and 6,534 bytes when all 20 scripts and styles
revalidate. This cuts initial transfer by about 68% and repeat transfer by
99.1% for clients with gzip support. HTTP headers, API calls and browser
rendering time are excluded. The launch page and API retain no-store.
Only the public scripts and stylesheet can reuse a browser copy. The
server retains a bounded number of compressed interface assets in memory.

## Reproduce

Run from a source checkout with the project dependencies installed.
The chat benchmark additionally needs Python Playwright and Chromium.
Use a disposable test environment. The scripts below use synthetic data.

```sh
PYTHONPATH=src .venv/bin/python scripts/benchmark_library_hotspots.py --quick
PYTHONPATH=src .venv/bin/python scripts/benchmark_library_hotspots.py
PYTHONPATH=src .venv/bin/python scripts/benchmark_interface.py
.venv/bin/python scripts/benchmark_chat_stream_ui.py --runs 7
PYTHONPATH=src .venv/bin/python scripts/verify_model_guide_ui.py
```

For a paired library or transfer comparison run the same script with
`PYTHONPATH` pointing to the other checkout's `src` directory. For chat,
add `--baseline-app /path/to/previous/src/jarvis/static/app.js` to the
benchmark command. Use only source you trust. A result on a new computer
can differ substantially from these timings.
