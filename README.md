# Vacancy Feed Engine

A configurable Python toolkit for retrieving and normalizing publicly available vacancy listings. It keeps collection, deduplication and source-health accounting separate from downstream eligibility decisions.

## Capabilities

- Configurable role, region and remote searches using JobSpy where permitted.
- Shared Greenhouse, Lever, Ashby and SmartRecruiters public-board adapters.
- Bounded concurrent collection, provider-specific backoff on access restrictions, page-rotation and catch-up windows.
- JSON manifests and shards, stable listing identifiers, evidence excerpts, explicit uncertainty and partial-coverage diagnostics.
- Offline unit tests; no logins, API credentials, application automation or personal eligibility criteria.

## Local use

```bash
python -m venv .venv
# Activate the environment for your OS.
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python collector.py --config config.json --registry companies.json --output-dir data --smoke
```

The checked-in config is an illustrative example, not a production configuration. Populate a local registry with verified public board slugs and evidence URLs. Set country, locations, role aliases and reasonable source/time budgets in your configuration. Review applicable source terms and use only permitted public interfaces. Stop on provider blocks; do not circumvent access restrictions, CAPTCHAs or rate limits. A returned page is not proof of complete coverage.

## Deployment and privacy

This repository contains only the generic engine, examples, and synthetic tests. Do not publish production configuration, private destination identifiers, raw results, candidate preferences, credentials, run diagnostics or state in this repository. `data/` is ignored. The CI job exercises offline tests with read-only permissions.

A bounded deployment workflow supports a separate private Git repository for configuration/state/output. All private-repository credentials belong in GitHub Actions secrets, with narrowly scoped access to the private destination and a limited lifetime. No plaintext collection artifacts are uploaded. Scheduled feed delivery runs twice daily with a conservative job time limit. It is intended only for this repository's specific collection software and its permitted public data sources. Keep manual smoke mode for testing and review actual source coverage before expansion. Use standard runners responsibly for workflows related to this software project; do not treat public Actions as a general-purpose free server. Do not execute credential-bearing jobs from forks or untrusted pull requests.

The bridge uses an explicit repository identifier and token, checks out only the intended destination, reads config and registry, runs the engine with log output suppressed, validates new manifests/shards, and commits only managed data files to the private main branch. Concurrent updates are rejected rather than force-pushed. Use distinct private storage for anything that includes resumes, identity documents or application credentials. Do not add those here or to the feed repository. 
