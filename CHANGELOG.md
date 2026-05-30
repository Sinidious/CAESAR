# Changelog

All notable changes to CAESAR will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

This file is maintained automatically by
[release-please](https://github.com/googleapis/release-please) from
[Conventional Commits](https://www.conventionalcommits.org) on `main`.

## [0.6.0](https://github.com/Sinidious/CAESAR/compare/v0.5.0...v0.6.0) (2026-05-21)


### Features

* **dashboard:** per-cookie session records + revoke endpoints (SR-007 fu) ([#125](https://github.com/Sinidious/CAESAR/issues/125)) ([20b9fa5](https://github.com/Sinidious/CAESAR/commit/20b9fa547862684a0bac0a01eea97131b54dab3a))
* **dashboard:** vendor htmx, drop unpkg from CSP (SR-010 fu) ([#122](https://github.com/Sinidious/CAESAR/issues/122)) ([19f25ce](https://github.com/Sinidious/CAESAR/commit/19f25cee5c96d4f162bd3e40a2bbced118d51e5a))
* **plugins:** v2.0 PR1 — entry-point discovery + PluginContext (ADR-0035) ([#127](https://github.com/Sinidious/CAESAR/issues/127)) ([8a19d28](https://github.com/Sinidious/CAESAR/commit/8a19d28421189d06d5d025fb1963d8c6fd7062e8))
* **plugins:** v2.0 PR2 — advertise plugin tools + policy gating (ADR-0035) ([#128](https://github.com/Sinidious/CAESAR/issues/128)) ([c0ceea1](https://github.com/Sinidious/CAESAR/commit/c0ceea1b75827e34648cfd8501c17877761e681c))
* **policy:** extend allow-list to device_id/area_id/label_id/floor_id + data values (SR-005 fu) ([#123](https://github.com/Sinidious/CAESAR/issues/123)) ([11f5a7b](https://github.com/Sinidious/CAESAR/commit/11f5a7bbf171725782d3db798476dde91d5469a7))
* **server:** bearer-token auth on /v1/chat + /v1/devices (SR-001 fu) ([#121](https://github.com/Sinidious/CAESAR/issues/121)) ([9e77c74](https://github.com/Sinidious/CAESAR/commit/9e77c749e4c04e9d89bd5bc3ce88cf3c33574a79))


### Documentation

* build-a-plugin page (v2.0 PR3, ADR-0035) ([#129](https://github.com/Sinidious/CAESAR/issues/129)) ([dcd4b27](https://github.com/Sinidious/CAESAR/commit/dcd4b27de4dffc74ada957382e820f68a5af22f1))
* plan v2.0 — Legion plugin loader (ADR-0035) ([#118](https://github.com/Sinidious/CAESAR/issues/118)) ([a740699](https://github.com/Sinidious/CAESAR/commit/a740699fe2e97c474e2f3a6d0411e6e9ec412af4))
* refresh ARCHITECTURE.md and GLOSSARY.md ([#134](https://github.com/Sinidious/CAESAR/issues/134)) ([ca4bd7a](https://github.com/Sinidious/CAESAR/commit/ca4bd7a1cb11013d338c58f825275df91bb82fa7))
* refresh README + rewrite CONFIGURATION.md ([#132](https://github.com/Sinidious/CAESAR/issues/132)) ([4ad308e](https://github.com/Sinidious/CAESAR/commit/4ad308e33dfc2ed333e89cee03ddb22554244abb))
* refresh SECURITY-MODEL.md ([#135](https://github.com/Sinidious/CAESAR/issues/135)) ([0834020](https://github.com/Sinidious/CAESAR/commit/083402051f6209edbefc634844fb4465d3f80944))
* rewrite .env.example to match current schema ([#133](https://github.com/Sinidious/CAESAR/issues/133)) ([d003415](https://github.com/Sinidious/CAESAR/commit/d003415e8d3e83d3ba2fa7cacebdf9649ee95d2f))
* **security:** flip SR-009 to Closed — v1.2 NKEY auth was never reflected in the gap table ([#120](https://github.com/Sinidious/CAESAR/issues/120)) ([bdb7360](https://github.com/Sinidious/CAESAR/commit/bdb7360b323a2d4e31ff88819b80963df33c8e34))

## [0.5.0](https://github.com/Sinidious/CAESAR/compare/v0.4.0...v0.5.0) (2026-05-19)


### Features

* **dashboard:** v1.8 — facts view with edit + delete (ADR-0033) ([#104](https://github.com/Sinidious/CAESAR/issues/104)) ([22780a6](https://github.com/Sinidious/CAESAR/commit/22780a634a18813cab0b8e3fe52a967bb7c98ec9))
* **memory:** add v1.9 memory.summarise background worker ([#108](https://github.com/Sinidious/CAESAR/issues/108)) ([9d6f63a](https://github.com/Sinidious/CAESAR/commit/9d6f63afe6c9009e6602fb1905725b70884e5f70))
* **memory:** auto-recall episode summaries in /v1/chat + ProactiveRunner ([#109](https://github.com/Sinidious/CAESAR/issues/109)) ([a6ce9ac](https://github.com/Sinidious/CAESAR/commit/a6ce9ac32e6716b09c97e5daba17dfe9efabc170))
* **memory:** importance ranking for facts + dashboard column ([#110](https://github.com/Sinidious/CAESAR/issues/110)) ([e449738](https://github.com/Sinidious/CAESAR/commit/e449738b272a6739ee7d4cbda864408fec17497b))
* **memory:** v1.8 — facts retrieval + auto-inject into chat (ADR-0033) ([#103](https://github.com/Sinidious/CAESAR/issues/103)) ([b341074](https://github.com/Sinidious/CAESAR/commit/b34107468b7b5304ded461fbaf2e63566d85a83c))
* **memory:** v1.8 — memory.extract worker for personal facts (ADR-0033) ([#92](https://github.com/Sinidious/CAESAR/issues/92)) ([53dca5b](https://github.com/Sinidious/CAESAR/commit/53dca5b1e8f8f4d0024f7b8c7325d8dac07c1aac))
* **memory:** v1.8 — personal_facts schema + FactsStore (ADR-0033) ([#91](https://github.com/Sinidious/CAESAR/issues/91)) ([dd2b920](https://github.com/Sinidious/CAESAR/commit/dd2b920655bd1d25b7b14a30ee4e6002482fb307))
* **memory:** v1.9 — episode_summaries schema + EpisodesStore (ADR-0034) ([#107](https://github.com/Sinidious/CAESAR/issues/107)) ([666f94c](https://github.com/Sinidious/CAESAR/commit/666f94cb1e92c649aa7da66154047c1b42aba74f))
* **proactive:** v1.7 — WebhookSource + dispatcher + route (ADR-0032) ([#87](https://github.com/Sinidious/CAESAR/issues/87)) ([2cdf420](https://github.com/Sinidious/CAESAR/commit/2cdf42066ab016f1588c360346cca0a0c27b1bf9))
* **proactive:** v1.7 — wire webhook dispatcher + caesar init + e2e (ADR-0032) ([#88](https://github.com/Sinidious/CAESAR/issues/88)) ([1b333da](https://github.com/Sinidious/CAESAR/commit/1b333dabced8783b80906518bef09c085c822441))


### Documentation

* plan v1.7 — webhook triggers (ADR-0032) ([#85](https://github.com/Sinidious/CAESAR/issues/85)) ([ab85a79](https://github.com/Sinidious/CAESAR/commit/ab85a790e810bdd1e6046912013db1f81c19a42e))
* plan v1.8 — personal facts (ADR-0033) ([#90](https://github.com/Sinidious/CAESAR/issues/90)) ([ba90463](https://github.com/Sinidious/CAESAR/commit/ba9046306192925c92b523768537fab0fb2f60a8))
* plan v1.9 — episodes and decay (ADR-0034) ([#106](https://github.com/Sinidious/CAESAR/issues/106)) ([aee617f](https://github.com/Sinidious/CAESAR/commit/aee617fa677912281eabb005cce80a3409fa982e))
* v1.7 — webhook triggers operator guide ([#89](https://github.com/Sinidious/CAESAR/issues/89)) ([e3b2be0](https://github.com/Sinidious/CAESAR/commit/e3b2be07e3eaff6be45ff9989a3f99cd1e5f1902))
* v1.8 — memory polish operator guide ([#105](https://github.com/Sinidious/CAESAR/issues/105)) ([b2b623d](https://github.com/Sinidious/CAESAR/commit/b2b623d00357bfe52812e8f4c9f08b071af6b9e7))
* v1.9 memory — episodes, auto-recall, and importance ranking ([#111](https://github.com/Sinidious/CAESAR/issues/111)) ([434893a](https://github.com/Sinidious/CAESAR/commit/434893a426969fe16bc9dd3432664a49a7ad3c2a))


### Build System

* **deps:** update alembic requirement from &gt;=1.14.0 to &gt;=1.18.4 ([#94](https://github.com/Sinidious/CAESAR/issues/94)) ([b96068f](https://github.com/Sinidious/CAESAR/commit/b96068ff0ab668a2a21ed9cead24e2806161c490))
* **deps:** update pydantic-settings requirement from &gt;=2.6.0 to &gt;=2.14.1 ([#101](https://github.com/Sinidious/CAESAR/issues/101)) ([1dbb0d6](https://github.com/Sinidious/CAESAR/commit/1dbb0d6ae285b26c320ccd98c33433d2690b4def))
* **deps:** update sqlalchemy requirement from &gt;=2.0.36 to &gt;=2.0.49 ([#98](https://github.com/Sinidious/CAESAR/issues/98)) ([3e2a91f](https://github.com/Sinidious/CAESAR/commit/3e2a91fb5fa419d2131b489f17ec0e30175568fc))
* **deps:** update typer requirement from &gt;=0.13.0 to &gt;=0.25.1 ([#95](https://github.com/Sinidious/CAESAR/issues/95)) ([cf32e67](https://github.com/Sinidious/CAESAR/commit/cf32e67c1f77fb6cb4aba98b4ff87d52549f988b))
* **deps:** update tzdata requirement from &gt;=2024.1 to &gt;=2026.2 ([#93](https://github.com/Sinidious/CAESAR/issues/93)) ([08fa257](https://github.com/Sinidious/CAESAR/commit/08fa257c99d83f71f0f37498fa2ef6fc2520ea01))

## [0.4.0](https://github.com/Sinidious/CAESAR/compare/v0.3.0...v0.4.0) (2026-05-18)


### Features

* **cli:** v1.4 — caesar init writes a working starter config (ADR-0029) ([#71](https://github.com/Sinidious/CAESAR/issues/71)) ([d76f5b3](https://github.com/Sinidious/CAESAR/commit/d76f5b31cee5021d8f0424efc62d04caf5858a0d))
* **ha:** v1.6 — resilient HA event subscription (ADR-0031) ([#81](https://github.com/Sinidious/CAESAR/issues/81)) ([7f229ea](https://github.com/Sinidious/CAESAR/commit/7f229ea514f85075c4826c4b5f1e84731fb12b28))
* **legion:** v1.3 — calculator worker (ADR-0028) ([#66](https://github.com/Sinidious/CAESAR/issues/66)) ([9fd48c5](https://github.com/Sinidious/CAESAR/commit/9fd48c55bf7787366f4616089470bc4e27d866e0))
* **legion:** v1.3 — calendar-read worker via CalDAV (ADR-0028) ([#68](https://github.com/Sinidious/CAESAR/issues/68)) ([0332ee9](https://github.com/Sinidious/CAESAR/commit/0332ee90c67db793fc8fae7c27e88e3daa828757))
* **legion:** v1.3 — web-search worker via SearXNG (ADR-0028) ([#67](https://github.com/Sinidious/CAESAR/issues/67)) ([ab761be](https://github.com/Sinidious/CAESAR/commit/ab761be96bf9e1f17b8ff8a446b8f438c070a04e))
* **legion:** v1.5 — notify worker backed by ntfy.sh (ADR-0030) ([#77](https://github.com/Sinidious/CAESAR/issues/77)) ([a5c411d](https://github.com/Sinidious/CAESAR/commit/a5c411d2221c9b393884e7854b6d31750a1b9b05))
* **policy:** v1.3 — generalise Policy Engine to ToolCall (ADR-0028) ([#64](https://github.com/Sinidious/CAESAR/issues/64)) ([c2bb418](https://github.com/Sinidious/CAESAR/commit/c2bb418576b644b5bf1882b3aec5a5f9febf471e))
* **proactive:** v1.5 — end-to-end proactive flow (ADR-0030) ([#78](https://github.com/Sinidious/CAESAR/issues/78)) ([1fe306d](https://github.com/Sinidious/CAESAR/commit/1fe306d6f86a287349e16dd9f9ea55dcd4e38734))
* **proactive:** v1.5 — scheduler + schedules.yaml (ADR-0030) ([#76](https://github.com/Sinidious/CAESAR/issues/76)) ([a59d428](https://github.com/Sinidious/CAESAR/commit/a59d4281c9ca9a70574323050a199987a3f4ba64))
* **proactive:** v1.6 — HA event driver + triggers.yaml rename (ADR-0031) ([#83](https://github.com/Sinidious/CAESAR/issues/83)) ([56a25e5](https://github.com/Sinidious/CAESAR/commit/56a25e54394465b317c5b14b0341859b135827e6))
* **proactive:** v1.6 — HASource trigger variant + matcher (ADR-0031) ([#82](https://github.com/Sinidious/CAESAR/issues/82)) ([3ad1495](https://github.com/Sinidious/CAESAR/commit/3ad1495f4fa96d53d9cc27c78a165cf943738cd2))


### Documentation

* plan v1.4 — install in 10 minutes (ADR-0029) ([#70](https://github.com/Sinidious/CAESAR/issues/70)) ([ce68aec](https://github.com/Sinidious/CAESAR/commit/ce68aec619c569fefcd5cd490a9f459dfecd0bb4))
* plan v1.5 — proactivity (ADR-0030) ([#75](https://github.com/Sinidious/CAESAR/issues/75)) ([e12fc98](https://github.com/Sinidious/CAESAR/commit/e12fc98c6ae9e79ed65df6a3a751983faaec4f62))
* plan v1.6 — HA event triggers (ADR-0031) ([#80](https://github.com/Sinidious/CAESAR/issues/80)) ([f63d440](https://github.com/Sinidious/CAESAR/commit/f63d440e0b74371ebd934f82922a4f0027faed07))
* v1.3 — 'Add your own tool' page ([#69](https://github.com/Sinidious/CAESAR/issues/69)) ([fe1d0bc](https://github.com/Sinidious/CAESAR/commit/fe1d0bcfc1e9e8790a19575651118d95acb93b02))
* v1.4 — quickstart in 10 minutes ([#74](https://github.com/Sinidious/CAESAR/issues/74)) ([915ba38](https://github.com/Sinidious/CAESAR/commit/915ba386229b8b7aec719b83a918ebd6dee1d336))
* v1.5 — proactive CAESAR operator guide ([#79](https://github.com/Sinidious/CAESAR/issues/79)) ([2a2527b](https://github.com/Sinidious/CAESAR/commit/2a2527bcac6c5d1c22d7fc41e6753eec6974173c))
* v1.6 — HA event triggers operator guide ([#84](https://github.com/Sinidious/CAESAR/issues/84)) ([be1f9cf](https://github.com/Sinidious/CAESAR/commit/be1f9cf717fdac0195cd105646a67e510015a262))


### Build System

* **docker:** v1.4 — multi-stage Dockerfile + reference compose stack (ADR-0029) ([#72](https://github.com/Sinidious/CAESAR/issues/72)) ([3befc06](https://github.com/Sinidious/CAESAR/commit/3befc061b9830b38c90382664c22c7d02fc5540d))

## [0.3.0](https://github.com/Sinidious/CAESAR/compare/v0.2.0...v0.3.0) (2026-05-17)


### Features

* **bus:** v1.2 — NATS NKEY auth wiring (ADR-0027) ([#60](https://github.com/Sinidious/CAESAR/issues/60)) ([5987070](https://github.com/Sinidious/CAESAR/commit/598707067507ced979ac7bdb5299d617dc779edc))
* **legion:** v1.2 — worker bootstrap CLI + example NATS conf + docs (ADR-0027) ([#61](https://github.com/Sinidious/CAESAR/issues/61)) ([8fcc37c](https://github.com/Sinidious/CAESAR/commit/8fcc37cf2c682a1608091c4e0ffa53894ce881d5))
* **llm:** v1.1 — Ollama provider for fully-local operation (ADR-0026) ([#56](https://github.com/Sinidious/CAESAR/issues/56)) ([ceeca2d](https://github.com/Sinidious/CAESAR/commit/ceeca2ddd41e4bf8b380db5b1f5d7df8b54dbb31))
* **llm:** v1.1 — OpenAI provider + multi-provider config (ADR-0026) ([#55](https://github.com/Sinidious/CAESAR/issues/55)) ([f6cf0d0](https://github.com/Sinidious/CAESAR/commit/f6cf0d0df7f997e8101ba2271474b44e18acfcba))
* **llm:** v1.1 — per-task LLM routing (ADR-0026) ([#57](https://github.com/Sinidious/CAESAR/issues/57)) ([0d3f537](https://github.com/Sinidious/CAESAR/commit/0d3f5375044bb22a4301398ee9a0ec05a2666ca1))


### Bug Fixes

* **brain:** always inject safety preamble before LLM calls (SR-004) ([#48](https://github.com/Sinidious/CAESAR/issues/48)) ([7ccde7a](https://github.com/Sinidious/CAESAR/commit/7ccde7abdbd6f8d48f99bef07460f01a1c1e06d9))
* **dashboard:** bundle SR-007/010/012 hardening ([#49](https://github.com/Sinidious/CAESAR/issues/49)) ([9f95c75](https://github.com/Sinidious/CAESAR/commit/9f95c75ae048991a3f854010bd9921c88b153f91))
* **dashboard:** decouple cookie signing from auth token (SR-006) ([#52](https://github.com/Sinidious/CAESAR/issues/52)) ([de104fb](https://github.com/Sinidious/CAESAR/commit/de104fb81046ab7afa46eb41e89c6fed97b5cb40))
* **dashboard:** rate-limit /dashboard/login (SR-002) ([#46](https://github.com/Sinidious/CAESAR/issues/46)) ([deedaff](https://github.com/Sinidious/CAESAR/commit/deedaffd459ebf59cc53e0d7c9db43066c12b56c))
* **db:** clamp audit-payload string size at write (SR-008) ([#50](https://github.com/Sinidious/CAESAR/issues/50)) ([7709f5f](https://github.com/Sinidious/CAESAR/commit/7709f5feb3655b7c1f774a8346551e513948da31))
* **metrics:** optional bearer auth on /metrics (SR-003) ([#53](https://github.com/Sinidious/CAESAR/issues/53)) ([5330e9b](https://github.com/Sinidious/CAESAR/commit/5330e9bb44824ec722a0d36409890e38f0455176))
* **policy:** constrain target.entity_id per allow-list rule (SR-005) ([#47](https://github.com/Sinidious/CAESAR/issues/47)) ([9a0dd11](https://github.com/Sinidious/CAESAR/commit/9a0dd11abce58cfc778dd936ecaa31ac37f1126c))
* **server:** bind to loopback by default (SR-001) ([#44](https://github.com/Sinidious/CAESAR/issues/44)) ([74ef20c](https://github.com/Sinidious/CAESAR/commit/74ef20c0ec5bd89b3c3e9bfa839d99ccfa3e7bc5))


### Documentation

* **llm:** v1.1 — 'How to pick a model' page ([#58](https://github.com/Sinidious/CAESAR/issues/58)) ([29fe89e](https://github.com/Sinidious/CAESAR/commit/29fe89e5247992290f4f07942d6e13905ee1c7a0))
* plan v1.1 — provider flexibility (ADR-0026) ([#54](https://github.com/Sinidious/CAESAR/issues/54)) ([9101e24](https://github.com/Sinidious/CAESAR/commit/9101e249369fd6ceaa2851cb030237da56997c30))
* plan v1.2 — multi-host Legion (ADR-0027) ([#59](https://github.com/Sinidious/CAESAR/issues/59)) ([5794794](https://github.com/Sinidious/CAESAR/commit/579479472b5a3fc6f9c016df6ff59c5806231c94))
* plan v1.3 — tools beyond HA (ADR-0028) ([#63](https://github.com/Sinidious/CAESAR/issues/63)) ([59ab07b](https://github.com/Sinidious/CAESAR/commit/59ab07baf96b68f5559e2ab832b0757654cfbd60))

## [0.2.0](https://github.com/Sinidious/CAESAR/compare/v0.1.2...v0.2.0) (2026-05-17)


### Features

* **bus:** v0.3 PR A — NATS bus, Legion protocol, worker registry ([#29](https://github.com/Sinidious/CAESAR/issues/29)) ([89bdb34](https://github.com/Sinidious/CAESAR/commit/89bdb34486523270d05187ec1f9615fe0cb19aa5))
* **dashboard:** v0.5 PR A — live audit log dashboard (ADR-0021) ([#33](https://github.com/Sinidious/CAESAR/issues/33)) ([c16986c](https://github.com/Sinidious/CAESAR/commit/c16986ca7f5433f61c4b7a56e534504755fbd516))
* **dashboard:** v0.5 PR B — intent timeline + agent activity ([#34](https://github.com/Sinidious/CAESAR/issues/34)) ([daa9349](https://github.com/Sinidious/CAESAR/commit/daa93491e0c5a666c206dfaf4063093276240f3e))
* **dashboard:** v0.5 PR C — settings UI to edit the brain's system prompt (closes v0.5) ([#35](https://github.com/Sinidious/CAESAR/issues/35)) ([578ee73](https://github.com/Sinidious/CAESAR/commit/578ee7313f114fdc19dda56dc313b49361a341cb))
* **db:** v1.0 — backup/restore CLI via SQLite Online Backup API ([#36](https://github.com/Sinidious/CAESAR/issues/36)) ([fa5765d](https://github.com/Sinidious/CAESAR/commit/fa5765d6ef3653823164a068f42f7adba7e5531d))
* **docs:** v1.0 — mkdocs-material site on GitHub Pages (ADR-0024) ([#39](https://github.com/Sinidious/CAESAR/issues/39)) ([78931e4](https://github.com/Sinidious/CAESAR/commit/78931e4a3c6a04b296170ea42333195d4ac84c6f))
* **ha:** v0.2 PR A — HA Bridge (REST + WS) + policy stub + device routes ([#26](https://github.com/Sinidious/CAESAR/issues/26)) ([c0a7202](https://github.com/Sinidious/CAESAR/commit/c0a7202375421ce3854e273cedc1cd6d41b37f9b))
* **legion:** v0.3 PR B — memory-recall worker + recall_memory brain tool ([#30](https://github.com/Sinidious/CAESAR/issues/30)) ([cae6098](https://github.com/Sinidious/CAESAR/commit/cae6098fc34b3c8c751256424b3f33525dad5170))
* **memory:** v0.4 PR A — episodic TTL retention sweep (ADR-0020) ([#31](https://github.com/Sinidious/CAESAR/issues/31)) ([a0720f7](https://github.com/Sinidious/CAESAR/commit/a0720f7df1efb2e4e609e7d56787a6dd54fe5347))
* **memory:** v0.4 PR B — semantic recall via embeddings (closes v0.4) ([#32](https://github.com/Sinidious/CAESAR/issues/32)) ([c73ec09](https://github.com/Sinidious/CAESAR/commit/c73ec09c70233cbfa64c1c58db4a0a34ab3b6e32))
* **metrics:** v1.0 — Prometheus /metrics endpoint ([#37](https://github.com/Sinidious/CAESAR/issues/37)) ([ef263e1](https://github.com/Sinidious/CAESAR/commit/ef263e1aa0e07e9a4a3c56efabdcbb11aa8e1059))
* **policy:** v0.2 PR B — YAML allow-list policy replaces DenyAllPolicy ([#27](https://github.com/Sinidious/CAESAR/issues/27)) ([ff5238d](https://github.com/Sinidious/CAESAR/commit/ff5238d077964fe9fcde26497b67427bce68c9f9))
* **tracing:** v1.0 — opt-in OpenTelemetry tracing (ADR-0023) ([#38](https://github.com/Sinidious/CAESAR/issues/38)) ([d73e5b1](https://github.com/Sinidious/CAESAR/commit/d73e5b1d849f6cd1a95403462adb86f629ad4174))
* v0.1 Praetor heartbeat — FastAPI + LangGraph echo + audit ([#25](https://github.com/Sinidious/CAESAR/issues/25)) ([476e876](https://github.com/Sinidious/CAESAR/commit/476e8766a6a3f7be862911eeca2747019d4806b6))
* v0.2 PR C — LLM tool-use closes the speak-to-the-house gate ([#28](https://github.com/Sinidious/CAESAR/issues/28)) ([00b8a93](https://github.com/Sinidious/CAESAR/commit/00b8a931bad9b79430dbbca818b04618ec318f36))


### Bug Fixes

* **ci:** explicitly disable CLA lock-on-merge ([#24](https://github.com/Sinidious/CAESAR/issues/24)) ([dde5c00](https://github.com/Sinidious/CAESAR/commit/dde5c00ea0e03545e97041d0bd086d2e8383aaf6))


### Documentation

* **security:** v1.0 — lightweight security review (ADR-0025) ([#40](https://github.com/Sinidious/CAESAR/issues/40)) ([f58adb5](https://github.com/Sinidious/CAESAR/commit/f58adb5a79b6b512b15accb14b16cf27fde275ac))

## [0.1.2](https://github.com/Sinidious/CAESAR/compare/v0.1.1...v0.1.2) (2026-05-16)


### Bug Fixes

* allow release-please-- branches and replace broken CI badge ([#23](https://github.com/Sinidious/CAESAR/issues/23)) ([b8716f3](https://github.com/Sinidious/CAESAR/commit/b8716f3c59addf38403f37238efa2efe96ef819d))


### Documentation

* correct CLA required check name (cla, not CLA Assistant Lite) ([#17](https://github.com/Sinidious/CAESAR/issues/17)) ([48bc6a1](https://github.com/Sinidious/CAESAR/commit/48bc6a17e611a610473054b01d699a83c559c537))

## [0.1.1](https://github.com/Sinidious/CAESAR/compare/v0.1.0...v0.1.1) (2026-05-16)


### Documentation

* **adr:** record configuration loader and layered sources (ADR-0017) ([#10](https://github.com/Sinidious/CAESAR/issues/10)) ([de04180](https://github.com/Sinidious/CAESAR/commit/de04180c5d68008d81cb298fcf2f88a242e2f819))
* **adr:** record SQLite persistence via SQLAlchemy Core and Alembic (ADR-0019) ([#13](https://github.com/Sinidious/CAESAR/issues/13)) ([93f95dd](https://github.com/Sinidious/CAESAR/commit/93f95ddc00310d322ca4c8ebeb739907d33341d2))
* **adr:** record structured logging with structlog (ADR-0018) ([#12](https://github.com/Sinidious/CAESAR/issues/12)) ([e6baa2f](https://github.com/Sinidious/CAESAR/commit/e6baa2fefb813d823ae6b1737162d7e9cc4024ab))


### Build System

* **deps-dev:** bump the dev-dependencies group across 1 directory with 8 updates ([#8](https://github.com/Sinidious/CAESAR/issues/8)) ([3c7769b](https://github.com/Sinidious/CAESAR/commit/3c7769b87a027ddddc98f2e7d910fc7121290594))

## 0.1.0 (2026-05-16)


### Documentation

* add architecture, roadmap, glossary, security model, configuration ([7adaf65](https://github.com/Sinidious/CAESAR/commit/7adaf65974da8b699ba6ed38088dbf09408e8c66))
* **adr:** record first 15 architecture decisions ([84192d8](https://github.com/Sinidious/CAESAR/commit/84192d838cd2503c53ecdce9371e4e7f433757a0))
* **adr:** record repository and package layout (ADR-0016) ([b4a9743](https://github.com/Sinidious/CAESAR/commit/b4a9743e22c31c692da613abfdecfd98bed9457c))
* **adr:** repository and package layout (ADR-0016) ([15b9d1a](https://github.com/Sinidious/CAESAR/commit/15b9d1ae85ba7eef3ed7d28faa2cb966147f2ea5))

## [Unreleased]

### Added

- Initial project scaffolding: license (PolyForm Noncommercial 1.0.0),
  CLA, contributor docs, security policy, code of conduct, and the
  first batch of architecture ADRs.
