# Crypto Research Terminal source package

This directory contains the FastAPI application and its verification tools.
The authoritative product overview, startup instructions and release history
are in the repository [README](../README.md) and [CHANGELOG](../CHANGELOG.md).

Install verification tools with `python -m pip install -e '.[verification]'`.
Run `python scripts/run_verification.py --gate all --output ../reports/<unique-run>`
to run quality and browser gates with an owned, disposable backend.
