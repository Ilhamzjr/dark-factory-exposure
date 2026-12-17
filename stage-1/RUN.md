# Exposure service

Python 3 standard library only; no dependencies to install.

## Run with Docker

```sh
docker build -t exposure .
docker run --rm -p 8080:8080 -e PORT=8080 -v exposure-data:/data exposure
```

The service listens on `PORT` (default 8080). State is persisted atomically to
`DATA_FILE` (default `/data/state.json` when `/data` is writable, otherwise
`./state.json`), so it survives a container restart when `/data` is a volume.

## Run without Docker

```sh
PORT=8080 python3 app.py
```

Health check: `GET /health`. Dashboard: `GET /dashboard`.
