# [1.16.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.15.1...1.16.0) (2026-09-28)


### Features

* **t0:** add 12 T0 detection improvements for better root-cause accuracy ([9ab29f7](https://gitlab.com/my-org/ai-platform/sentinel/commit/9ab29f79d2dec0f63e79a5c2e3fa604b27abeb18))

## [1.15.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.15.0...1.15.1) (2026-09-23)


### Bug Fixes

* added inference profile for sentinal ([03081d4](https://gitlab.com/my-org/ai-platform/sentinel/commit/03081d4b9355994a0141d6ae43bbfaca337d602c))

# [1.15.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.14.1...1.15.0) (2026-07-29)


### Features

* **readme:** update the readme ([7801045](https://gitlab.com/my-org/ai-platform/sentinel/commit/780104568ccfd62d41c8b0814d93da4140d4049a))

## [1.14.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.14.0...1.14.1) (2026-07-28)


### Bug Fixes

* **irsa:** add IRSA credential injection for BigQuery client auth ([fa01923](https://gitlab.com/my-org/ai-platform/sentinel/commit/fa01923371105d06e91a1cd74ea71e18625e69b1))

# [1.14.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.13.1...1.14.0) (2026-07-28)


### Features

* **gcp:** added bq support ([807b4cf](https://gitlab.com/my-org/ai-platform/sentinel/commit/807b4cf7452958ad3d441f8f41b8487cefc64ae8))

## [1.13.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.13.0...1.13.1) (2026-07-07)


### Bug Fixes

* fixes pipline invetsigatiin iuuse ([c54d844](https://gitlab.com/my-org/ai-platform/sentinel/commit/c54d844c43abc0a2f7023301a71bbdca986fa047))

# [1.13.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.12.0...1.13.0) (2026-07-05)


### Features

* add pipeline failure investigation ([8cc8a6a](https://gitlab.com/my-org/ai-platform/sentinel/commit/8cc8a6a8da05fdedd235ff104edd399075ad787e))

# [1.12.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.11.0...1.12.0) (2026-07-05)


### Features

* active chat indicator, evidence card fix, custom metric add/delete ([4b0df85](https://gitlab.com/my-org/ai-platform/sentinel/commit/4b0df85c51c1ab4be0623113ca97c9bccec1fdc5))

# [1.11.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.10.0...1.11.0) (2026-07-05)


### Bug Fixes

* fxes time issue of event ([69a1b88](https://gitlab.com/my-org/ai-platform/sentinel/commit/69a1b886ddcf44d466b9cc46ea9eae41c35898fc))


### Features

* perf optimizations — profile cache, parallel metrics, reduce RCA loops ([96b9264](https://gitlab.com/my-org/ai-platform/sentinel/commit/96b9264932a6ffa6f738aa3ca3d2f9954399e98f))
* perf optimizations, OTel observability, timeline fix ([10bda05](https://gitlab.com/my-org/ai-platform/sentinel/commit/10bda053306dfc2150251b12aed46d1c82c621ff))

# [1.10.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.9.0...1.10.0) (2026-07-04)


### Features

* service profiler with per-service context for code agent ([bc0393e](https://gitlab.com/my-org/ai-platform/sentinel/commit/bc0393e35cb1b6e0b421c1269e5600a89fadcd40))

# [1.9.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.8.7...1.9.0) (2026-07-04)


### Features

* multi-group GitLab discovery, S3 persistence for service repos, UI improvements ([97b1495](https://gitlab.com/my-org/ai-platform/sentinel/commit/97b149530d1ea116327d154b826d8c3a15190b96))

## [1.8.7](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.8.6...1.8.7) (2026-07-02)


### Bug Fixes

* fixes llm token expiration issue ([32ae46d](https://gitlab.com/my-org/ai-platform/sentinel/commit/32ae46d3861d09f2df84f819bd8233dcc792c2c3))

## [1.8.6](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.8.5...1.8.6) (2026-07-01)


### Bug Fixes

* add thread safety and failure tracking to vector memory ([ad11e6b](https://gitlab.com/my-org/ai-platform/sentinel/commit/ad11e6bc49516a7934dadff01208fad7b0e74f25))
* prevent graph hang by making vector memory indexing non-blocking ([c93c744](https://gitlab.com/my-org/ai-platform/sentinel/commit/c93c744af06a5a19bc488b4da8d18cd546666ba8))

## [1.8.5](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.8.4...1.8.5) (2026-07-01)


### Bug Fixes

* ui rendering issue ([0f0778d](https://gitlab.com/my-org/ai-platform/sentinel/commit/0f0778db2e34aa9557fb3f4c9286fa4955a2a583))

## [1.8.4](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.8.3...1.8.4) (2026-07-01)


### Bug Fixes

* debugging ([c0457d4](https://gitlab.com/my-org/ai-platform/sentinel/commit/c0457d4c8736e0782eab6cd64abd72856a7fcd4f))
* debugging ([f9220dc](https://gitlab.com/my-org/ai-platform/sentinel/commit/f9220dcd98ec221fad6defd82e0131a378c37e1f))
* debugging ([c976279](https://gitlab.com/my-org/ai-platform/sentinel/commit/c97627932565151f86f44e55ea8f3d00b9d436e1))
* debugging ([d0e07bd](https://gitlab.com/my-org/ai-platform/sentinel/commit/d0e07bda45eb1073903d9fc16ad420fb696b1ccd))
* test ([f0c7e2e](https://gitlab.com/my-org/ai-platform/sentinel/commit/f0c7e2e580e9840d6fd2399d6220ed0e2f8ff02e))

## [1.8.3](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.8.2...1.8.3) (2026-07-01)


### Bug Fixes

* UI rendering, session persistence, and follow-up detection ([7309cd2](https://gitlab.com/my-org/ai-platform/sentinel/commit/7309cd20a34db8ec019093b831ea7f3852668b02))

## [1.8.2](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.8.1...1.8.2) (2026-07-01)


### Bug Fixes

* render escalation results properly and persist state to session messages ([6e54312](https://gitlab.com/my-org/ai-platform/sentinel/commit/6e543122325f84816f42024a8f75833f0a485823))

## [1.8.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.8.0...1.8.1) (2026-07-01)


### Bug Fixes

* fixes some changes ([0f4d9de](https://gitlab.com/my-org/ai-platform/sentinel/commit/0f4d9de2a441aec3e4132e058f2978e401c68eb0))

# [1.8.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.7.0...1.8.0) (2026-06-30)


### Bug Fixes

* add UNKNOWN to Pydantic role Literals and fix established_facts bugs ([068edab](https://gitlab.com/my-org/ai-platform/sentinel/commit/068edab2a93ac3a48b59e126a6f6a102cecaa7ac))


### Features

* add per-call LLM token tracking with S3 persistence ([b4f1a0c](https://gitlab.com/my-org/ai-platform/sentinel/commit/b4f1a0c80a7fc491ee7b9f7205c85980a01d2260))

# [1.7.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.6.0...1.7.0) (2026-06-30)


### Features

* centralize signal config, dynamic confidence, and cross-prompt consistency ([ae0ed49](https://gitlab.com/my-org/ai-platform/sentinel/commit/ae0ed49ade9a95c10be3decfbb5b28ec8bc6f2e6))

# [1.6.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.5.2...1.6.0) (2026-06-29)


### Features

* Bayesian ensemble T0 detection with persistent baselines and registry consolidation ([89b1e0b](https://gitlab.com/my-org/ai-platform/sentinel/commit/89b1e0bb233f2f691d469c1cd5700edba39ccedb))

## [1.5.2](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.5.1...1.5.2) (2026-06-28)


### Bug Fixes

* token expiry global retry + lazy-load SentenceTransformer model ([f45a837](https://gitlab.com/my-org/ai-platform/sentinel/commit/f45a83701b84bb3aa324a8792b7456f2810b8a87))

## [1.5.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.5.0...1.5.1) (2026-06-28)


### Bug Fixes

* restore .streamlit/config.toml deleted in branding commit ([9686be1](https://gitlab.com/my-org/ai-platform/sentinel/commit/9686be1519c5076d70d8e1829521a5fcdfafaa3d))

# [1.5.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.4.3...1.5.0) (2026-06-28)


### Bug Fixes

* adjust S3 test to expect 2 calls (session + index) ([43a3335](https://gitlab.com/my-org/ai-platform/sentinel/commit/43a333538f13b0d0f95f007b4bf2f22fa009da47))
* remove all debug module imports from graph nodes ([57f689a](https://gitlab.com/my-org/ai-platform/sentinel/commit/57f689a827b53107a1cb366a16e8611269923c64))
* simplify S3 tests to use local storage ([48c1723](https://gitlab.com/my-org/ai-platform/sentinel/commit/48c1723cfbe59b11368fa47dc3eccd4c05872a43))


### Features

* remove unnnecscary file ([d4f5a1b](https://gitlab.com/my-org/ai-platform/sentinel/commit/d4f5a1bf781e538ba9f5c64fcf23d87b170c6c46))
* Sentinel branding overhaul with enhanced UI and investigation ID tracking ([33fc34c](https://gitlab.com/my-org/ai-platform/sentinel/commit/33fc34cf6d920894e11bae00640e1cf64730c24f))

## [1.4.3](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.4.2...1.4.3) (2026-06-25)


### Bug Fixes

* auto-retry Bedrock calls on expired token via LLM proxy ([cc0671a](https://gitlab.com/my-org/ai-platform/sentinel/commit/cc0671a20c672b141c37fb27d720e72f3907705c))

## [1.4.2](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.4.1...1.4.2) (2026-06-24)


### Bug Fixes

* add multi-agent review loop docs to README ([408f91c](https://gitlab.com/my-org/ai-platform/sentinel/commit/408f91cecad0c6c27dd30a08cd6672677b6eaecd))
* update README with Service Config UI, S3 persistence, feedback docs ([73941fb](https://gitlab.com/my-org/ai-platform/sentinel/commit/73941fbb998faa1bbbe099479f461b66d58e27ba))

## [1.4.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.4.0...1.4.1) (2026-06-24)


### Bug Fixes

* handle None user_context in config page auth check ([74e844f](https://gitlab.com/my-org/ai-platform/sentinel/commit/74e844fe1f81a5476d11143ee1b71f591090d8bc))
* sync S3 user edits AFTER build, not before (prevents overwrite) ([684d437](https://gitlab.com/my-org/ai-platform/sentinel/commit/684d4371c8cd6634b39d7785cb965d0d53d4a19f))

# [1.4.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.3.3...1.4.0) (2026-06-24)


### Bug Fixes

* customize feedback fields per type - Bug shows query+expected, Feature/General show single field ([7765a02](https://gitlab.com/my-org/ai-platform/sentinel/commit/7765a02faf2734a6dca086629e6bf8e97f795bf3))
* GCP log filter uses pod_name prefix + add Service Config UI page ([7c365a3](https://gitlab.com/my-org/ai-platform/sentinel/commit/7c365a339aec3d9cdca490ebc65dc7a67b1d3aaa))
* no K8s/S3 calls on page load - only on explicit button clicks ([f38a6d8](https://gitlab.com/my-org/ai-platform/sentinel/commit/f38a6d8f4a10ed69538c7259f9b39eb37e498c5e))
* rewrite service config UI - search filter, form-based saves, component tabs ([824824d](https://gitlab.com/my-org/ai-platform/sentinel/commit/824824d0831dd6db5113843beb1bb93e3e9be8a9))
* S3 feedback upload in background thread - no UI freeze ([2df70de](https://gitlab.com/my-org/ai-platform/sentinel/commit/2df70de315091a41c500a49ae14dae64541db364))
* service config UI widget keys and default namespace ([c1926a1](https://gitlab.com/my-org/ai-platform/sentinel/commit/c1926a19558d72a866e4d9f73a756b2e6ab44b00))
* show cluster info at top of config page, cache registry ([f89d200](https://gitlab.com/my-org/ai-platform/sentinel/commit/f89d200d2c755741cf2957502ca389f7d4864ada))
* show spinner during K8s service discovery instead of frozen UI ([ce805e7](https://gitlab.com/my-org/ai-platform/sentinel/commit/ce805e7429202e50a4e9d75c765cf1215dcbde9c))
* use native selectbox search instead of separate filter input ([ff7227c](https://gitlab.com/my-org/ai-platform/sentinel/commit/ff7227c8b9730238e7672790c0279f936e4f523e))
* use unique S3 key per feedback entry to prevent overwrites ([66047b7](https://gitlab.com/my-org/ai-platform/sentinel/commit/66047b7ce514bd251aea449efdb8e244683ef1d4))


### Features

* add namespace and service creation in config UI ([3536f60](https://gitlab.com/my-org/ai-platform/sentinel/commit/3536f60e25cad737853218397aa613d1387780c2))
* add service config tip note in sidebar ([87b3b45](https://gitlab.com/my-org/ai-platform/sentinel/commit/87b3b45814ea3fcb7457411554c63116a4ee271b))
* anonymous feedback form in sidebar ([9fd9139](https://gitlab.com/my-org/ai-platform/sentinel/commit/9fd913959bf0ba025847011e18f06566b26b96be))
* auto-discover cluster namespaces on config page load ([343528e](https://gitlab.com/my-org/ai-platform/sentinel/commit/343528ec6834d4bb1269530d648757632a89b945))
* auto-discover namespaces from K8s cluster in config UI ([83d6787](https://gitlab.com/my-org/ai-platform/sentinel/commit/83d67877eb0a1c27171152a9390f31ccd3549846))
* instant startup from S3 + discover services for empty namespaces ([94c8879](https://gitlab.com/my-org/ai-platform/sentinel/commit/94c88798ab364424d31ed795cb42f1bf045555cd))
* S3 persistence for service registry ([fe97173](https://gitlab.com/my-org/ai-platform/sentinel/commit/fe97173926b11d51e69a6fa2ab4d62fd0f48f3f7))
* welcome message with service config link on empty chat + clickable link in sidebar tip ([74ce7f2](https://gitlab.com/my-org/ai-platform/sentinel/commit/74ce7f208423a77407b84bd9a9cf1fff0bba50e6))


### Performance Improvements

* cache registry load in config page ([dbb4d5a](https://gitlab.com/my-org/ai-platform/sentinel/commit/dbb4d5a5ec78b2672bd7a678e9c9994db030dc57))

## [1.3.3](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.3.2...1.3.3) (2026-06-24)


### Bug Fixes

* upstream context resolution for code/GCP direct agents ([388cb6d](https://gitlab.com/my-org/ai-platform/sentinel/commit/388cb6de570af218d69d6dffe56d345cca60c7b2))

## [1.3.2](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.3.1...1.3.2) (2026-06-24)


### Bug Fixes

* handle list content blocks in subagent synthesis ([8496648](https://gitlab.com/my-org/ai-platform/sentinel/commit/84966488c4269f85309d619b28d12a9130cac214))
* include evaluation_queries.json in Docker image ([9a9f489](https://gitlab.com/my-org/ai-platform/sentinel/commit/9a9f48963adfb6570a4c831d5a052437923011ed))

## [1.3.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.3.0...1.3.1) (2026-06-24)


### Bug Fixes

* environment resolution uses DEFAULT_NAMESPACE before kubeconfig session to prevent wrong namespace on shared clusters ([dfa2da5](https://gitlab.com/my-org/ai-platform/sentinel/commit/dfa2da5a38bfae3880674696b21bd3966cbdc034))

# [1.3.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.2.1...1.3.0) (2026-06-24)


### Features

* **deploy:** run full setup_fresh.py without skip flags ([ea892d5](https://gitlab.com/my-org/ai-platform/sentinel/commit/ea892d5640837cc71f3389fbddd44e1ae154e4cf))

## [1.2.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.2.0...1.2.1) (2026-06-23)


### Bug Fixes

* **ci:** add empty .pre-commit-config.yaml for validate-mr template ([fd0b652](https://gitlab.com/my-org/ai-platform/sentinel/commit/fd0b652d122e6cac314375638b57b2cd52672b45))
* **ci:** override validate-mr to no-op, add torch CPU install for tests ([6f9c583](https://gitlab.com/my-org/ai-platform/sentinel/commit/6f9c5836dba233629301459cff06c8c14e81f383))
* **ci:** remove rules from validate-mr (conflicts with extended template) ([68d3f89](https://gitlab.com/my-org/ai-platform/sentinel/commit/68d3f891f3f39f685f7e58f072cfd686f7bdf557))
* **ci:** remove validate-mr job (requires hooks we don't use) ([6ac3906](https://gitlab.com/my-org/ai-platform/sentinel/commit/6ac3906b85324338312ad2657ed450bfc2e355e3))
* **imports:** correct knowledge_graph import paths ([52ea132](https://gitlab.com/my-org/ai-platform/sentinel/commit/52ea132e43f611f08f39859fa56b40ffe0e5b1b6))

# [1.2.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.1.0...1.2.0) (2026-06-23)


### Features

* **deploy:** run setup_fresh.py on startup and post-deploy ([712971e](https://gitlab.com/my-org/ai-platform/sentinel/commit/712971e657fbaf1623f5b15cbef8fa943b3b6da2))

# [1.1.0](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.13...1.1.0) (2026-06-23)


### Features

* **deploy:** add S3 log bucket config and bump resources to 4CPU/8Gi ([49d59a5](https://gitlab.com/my-org/ai-platform/sentinel/commit/49d59a59e330aa7bb2ea5b03f8e958159613fc65))

## [1.0.13](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.12...1.0.13) (2026-06-23)


### Bug Fixes

* **gcp-auth:** Add token rotation handling ([ce870cd](https://gitlab.com/my-org/ai-platform/sentinel/commit/ce870cd515a471c5e3ea9d6cff4970ed0d76bc32))
* **gcp-auth:** inject IRSA creds to bypass IMDS for GCP WIF ([f509d6e](https://gitlab.com/my-org/ai-platform/sentinel/commit/f509d6e30f512b2917853a49fd8fbe1e8cb491d1))

## [1.0.12](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.11...1.0.12) (2026-06-19)


### Bug Fixes

* replace gcloud CLI subprocess with google.auth Python SDK for GCP auth ([92654b5](https://gitlab.com/my-org/ai-platform/sentinel/commit/92654b5fb517388643905a0fb2a6dd2ec3c4bb39))

## [1.0.11](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.10...1.0.11) (2026-06-19)


### Bug Fixes

* set GCP project at startup, fix gitlab healthcheck for token_map ([b5344e1](https://gitlab.com/my-org/ai-platform/sentinel/commit/b5344e1be12ce549acbd68db871a60144e4bcb6e))

## [1.0.10](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.9...1.0.10) (2026-06-19)


### Bug Fixes

* use gcloud auth login --cred-file for Workload Identity Federation ([f4a179e](https://gitlab.com/my-org/ai-platform/sentinel/commit/f4a179e6e45db516f473c2874779bfc1affb5421))

## [1.0.9](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.8...1.0.9) (2026-06-19)


### Bug Fixes

* activate GCP service account at container startup for gcloud auth ([43723da](https://gitlab.com/my-org/ai-platform/sentinel/commit/43723da22537a3804c3f069f8b1affafbd95942a))

## [1.0.8](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.7...1.0.8) (2026-06-19)


### Bug Fixes

* add BEDROCK_REGION for cross-region inference profile support ([42b24c9](https://gitlab.com/my-org/ai-platform/sentinel/commit/42b24c9968751adaad8c45c7434d5d9c54c4571d))

## [1.0.7](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.6...1.0.7) (2026-06-19)


### Bug Fixes

* remove AWS_PROFILE=default from deploy values (no profiles in container) ([b54b57c](https://gitlab.com/my-org/ai-platform/sentinel/commit/b54b57c7e02de8ce041fec18906d04d4afb30e85))

## [1.0.6](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.5...1.0.6) (2026-06-19)


### Bug Fixes

* remove AWS_BEDROCK_PROFILE in deployed env to use IAM role ([62e0987](https://gitlab.com/my-org/ai-platform/sentinel/commit/62e0987e24490b04a34f2a45d54eb7cb32c4ea4a))

## [1.0.5](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.4...1.0.5) (2026-06-19)


### Bug Fixes

* fixed gcp secret creation command in delpoy job ([6c96c33](https://gitlab.com/my-org/ai-platform/sentinel/commit/6c96c3315134848ed9ceeb890a231a951f334b1a))

## [1.0.4](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.3...1.0.4) (2026-06-19)


### Bug Fixes

* CI job rules, Image tagging and chart values ([22cd065](https://gitlab.com/my-org/ai-platform/sentinel/commit/22cd0656974d48e3c1d10735f37482584e53feb8))

## [1.0.3](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.2...1.0.3) (2026-06-19)


### Bug Fixes

* Removed gcp creds from the env ([b4f1443](https://gitlab.com/my-org/ai-platform/sentinel/commit/b4f1443a2510fdea956ea916f68d3422285ce9e8))

## [1.0.2](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.1...1.0.2) (2026-06-19)


### Bug Fixes

* removed the gcp credentials ([f5b687c](https://gitlab.com/my-org/ai-platform/sentinel/commit/f5b687c84707bf62ff56d815c0545e5ca082eb91))

## [1.0.1](https://gitlab.com/my-org/ai-platform/sentinel/compare/1.0.0...1.0.1) (2026-06-19)


### Bug Fixes

* reduce the size of libraries ([4095edd](https://gitlab.com/my-org/ai-platform/sentinel/commit/4095edd6a72c06f444a866c7b3b1d27a3928c85e))

# 1.0.0 (2026-06-19)


### Bug Fixes

* Added deployment ([fb907ed](https://gitlab.com/my-org/ai-platform/sentinel/commit/fb907ede7374000395d3c37c656a18a7f413edfc))


### Features

* upadte the project structure ([138eaaa](https://gitlab.com/my-org/ai-platform/sentinel/commit/138eaaa0e17ed9e115beaa47ee2a500c44b8b538))
