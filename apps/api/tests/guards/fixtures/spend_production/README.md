# Spend files for tests that start production (M10 PR 10)

Every business here is fictional. The files say `synthetic: false` only because production
refuses a synthetic spend file (`deployed.require_spend_controls`, zara's S3), and the tests that
start a production app need a folder it accepts. This folder is read by tests only
(`tests/deployed.py`, `tests/guards/test_settings.py`); it is never a deployed configuration. The
deployable sample is `data/spend/`, whose files say `synthetic: true`.
