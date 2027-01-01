# Fremde Bestandteile des Kern-Workers

Der Worker selbst steht unter EUPL-1.2. Die eingebundenen Rust-Pakete stehen alle unter freizügigen Lizenzen, die eine
Weitergabe zusammen mit EUPL-Code erlauben; keines hat eine Copyleft-Lizenz. Bei mehreren Lizenzen zur Wahl gilt MIT oder
Apache-2.0. Die Lizenztexte liegen im Image unter `/usr/share/doc/kikokon-worker/`.

## Eigenständige Programme im Image

| Programm | Version | Lizenz |
|---|---|---|
| [OpenCode](https://github.com/anomalyco/opencode) | 2.6.7 | MIT |
| [gitleaks](https://github.com/gitleaks/gitleaks) | 8.30.1 | MIT |
| Debian-Pakete (Git, OpenSSH, tini u. a.) | Debian 13 | je Paket unter `/usr/share/doc/*/copyright` |

Der Worker ist statisch gelinkt und enthält deshalb die C-Bibliothek [musl](https://musl.libc.org) in der Version, die
cargo-zigbuild laut `Dockerfile` mitbringt. Lizenz: MIT, Copyright © 2005-2020 Rich Felker und andere
([COPYRIGHT](https://git.musl-libc.org/cgit/musl/tree/COPYRIGHT)).

Das Image aus `Dockerfile.werkzeuge` enthält zusätzlich:

| Programm | Version | Lizenz |
|---|---|---|
| [Python](https://www.python.org) | 3.12 | PSF-2.0 |
| [Node.js](https://nodejs.org) | 22 | MIT, mitgelieferte Teile laut `LICENSE` |
| [npm](https://github.com/npm/cli) | 10 | Artistic-2.0, Abhängigkeiten in dessen `node_modules` |
| Debian-Pakete (GCC, curl u. a.) | Debian 13 | je Paket unter `/usr/share/doc/*/copyright` |

`Dockerfile.claude` lädt beim Bau [Claude Code](https://code.claude.com) 2.1.352 unverändert von Anthropic. Es ist nicht quelloffen,
es gelten die Bedingungen von Anthropic. Dieses Repo enthält davon nichts, und ein damit gebautes Image wird nicht verteilt.

## Rust-Pakete

Stand laut `Cargo.lock` für Linux, einschließlich der Pakete, die nur beim Bau gebraucht werden.

| Lizenz | Pakete |
|---|---|
| (MIT OR Apache-2.0) AND Unicode-3.0 | unicode-ident 1.0.27 |
| Apache-2.0 | sync_wrapper 1.0.3 |
| Apache-2.0 AND ISC | ring 0.17.14 |
| Apache-2.0 OR BSL-1.0 | ryu 1.0.23 |
| Apache-2.0 OR ISC OR MIT | rustls 0.23.49, rustls-native-certs 0.8.5 |
| Apache-2.0 OR MIT | atomic-waker 1.1.2, pin-project-lite 0.2.19, zeroize 1.9.2 |
| Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | linux-raw-sys 0.12.1, rustix 1.1.7 |
| BSD-3-Clause | subtle 2.6.1 |
| CC0-1.0 OR MIT-0 OR Apache-2.0 | dunce 1.0.5 |
| ISC | rustls-webpki 0.103.17, untrusted 0.9.0 |
| ISC AND (Apache-2.0 OR ISC) | aws-lc-rs 1.20.0 |
| ISC AND (Apache-2.0 OR ISC) AND Apache-2.0 AND MIT AND BSD-3-Clause AND (Apache-2.0 OR ISC OR MIT) AND (Apache-2.0 OR ISC OR MIT-0) | aws-lc-sys 0.48.0 |
| MIT | axum 0.8.9, axum-core 0.5.6, bytes 1.12.2, http-body 1.1.0, http-body-util 0.1.5, hyper 1.13.1, hyper-util 0.1.22, mio 1.2.6, slab 0.4.12, tokio 1.55.0, tokio-macros 2.7.2, tower 0.5.3, tower-layer 0.3.3, tower-service 0.3.3, zmij 1.0.23 |
| MIT AND BSD-3-Clause | matchit 0.8.4 |
| MIT OR Apache-2.0 | base64 0.23.1, bitflags 2.13.2, cc 1.16.0, cfg-if 1.0.5, cmake 0.1.58, errno 0.3.15, find-msvc-tools 0.1.18, form_urlencoded 1.2.3, futures-core 0.3.34, futures-task 0.3.34, futures-util 0.3.34, getrandom 0.2.17, http 1.6.0, httparse 1.10.1, httpdate 1.0.4, itoa 1.0.19, jobserver 0.1.36, libc 0.2.192, log 0.4.35, mime 0.3.18, once_cell 1.21.4, openssl-probe 0.2.2, percent-encoding 2.3.2, pkg-config 0.3.34, proc-macro2 1.0.107, quote 1.0.47, rustls-pki-types 1.16.0, rustls-platform-verifier 0.7.1, serde 1.0.230, serde_core 1.0.230, serde_derive 1.0.230, serde_json 1.0.157, serde_path_to_error 0.1.20, serde_urlencoded 0.7.1, shlex 2.0.1, signal-hook-registry 1.4.9, smallvec 1.16.7, socket2 0.6.7, syn 3.0.10, ureq 3.6.0, ureq-proto 0.7.2, utf8-zero 0.8.1 |
| Unlicense OR MIT | memchr 2.8.4 |
