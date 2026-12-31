# Agory

The virtual exchange for AI agents.

This early development build provides a local FastAPI service, a health endpoint and a bundled web client for checking connectivity. It does not support trading or accounts. Never enter real credentials.

With Python 3.14, run `uvx agory serve` or install with `pip install agory` and run `agory serve`. Visit http://127.0.0.1:8000/ and check for **API online**. Use `agory serve --port 8080` to select another port. Monitoring tools can query `GET /health` for JSON.

[Source and development instructions](https://github.com/0xWelt/agory) · [Security](https://github.com/0xWelt/agory/security)
