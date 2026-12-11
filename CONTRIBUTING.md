# Contributing

Keep the default path offline and reproducible. Do not add captured web pages,
credentials, machine-specific paths, browser state, or network configuration.
The only network configuration in the repository is the template under
`stack/`; the generated `stack/.env` and `stack/searxng/settings.yml` must
never be committed.

Run the test suite and the static policy scan before opening a pull request:

```bash
python -m unittest discover -s tests -v
python -m hermes.cli policy scan .
```

Provider work must remain opt-in, loopback-only, and covered by failure tests.
