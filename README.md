# Prepricing

Prepricing is a small Flask app for importing plant-vendor catalogs, calculating retail prices, matching ordered items to inventory, and producing vendor and POS workbooks. It uses SQLite and stores the database and uploaded files together in `DATA_DIR`.

## Run locally

Python 3.11 or newer is required.

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
flask --app app run
```

Open <http://127.0.0.1:5000>. The app creates the database and tables on startup. Run tests with:

```sh
pytest
```

## Configuration

`DATA_DIR` controls where the SQLite database, uploads, and yearly archives live. It defaults to `./data`.

```sh
export DATA_DIR=/absolute/path/to/prepricing-data
```

`APP_PASSWORD` turns on HTTP Basic authentication. Leave it unset for no password, or set it before starting the app:

```sh
export APP_PASSWORD='choose-a-long-private-password'
flask --app app run
```

The username field may contain anything; the password must match `APP_PASSWORD`. The unauthenticated cloud health-check endpoint is `GET /health` and returns `ok`.

## Run with Docker

Build the image and mount a local directory at `/data` so the database and uploads survive container replacement:

```sh
docker build -t prepricing .
docker run --rm -p 8000:8000 \
  -e DATA_DIR=/data \
  -e APP_PASSWORD='choose-a-long-private-password' \
  -v "$(pwd)/data:/data" \
  prepricing
```

Open <http://127.0.0.1:8000>. The container runs Gunicorn and uses the host-provided `PORT`, falling back to `8000`.

## Where to change things

| Change | Where |
| --- | --- |
| Price-point list or target margin | Pricing Guide page; `pricing.py` for the formula |
| Default rubric, synonym lists, fuzzy threshold, size normalization, or highlight colors | `config.py` |
| Vendor costs, discounts, freight, and notes | Freight page |
| Column detection, mapping confidence, barcode handling, or row import behavior | `importer.py` |
| GGC barcode inventory replacement behavior | `inventory.py` and `inventory_views.py` |
| Exact and fuzzy matching rules | `matching.py` |
| Order calculations and autosave behavior | `order.py` and `static/order.js` |
| Export headers, filtering, workbook layout, or file names | `exporter.py` |
| Database tables and first-run seeding | `db.py` |
| Page layout and colors | `templates/` and `static/style.css` |

## Moving to the cloud

Run one small server instance with one persistent disk mounted at `/data`. Do not scale to multiple instances: SQLite and the uploaded source files live on that one disk. Set exactly these application environment variables:

```text
DATA_DIR=/data
APP_PASSWORD=<a-long-private-password>
```

The Docker image already listens on `${PORT:-8000}`. Render and Railway inject `PORT`; on Fly.io, set the service's internal port to `8000`. Configure `/health` as the health-check path.

Three straightforward options:

| Host | Persistent storage setup |
| --- | --- |
| [Render](https://render.com/docs/disks) | Create a Docker web service, attach a paid persistent disk at `/data`, set the two variables above, and use `/health` as the health-check path. |
| [Railway](https://docs.railway.com/volumes) | Deploy the Dockerfile, attach a volume with mount path `/data`, and set the two variables above. |
| [Fly.io](https://fly.io/volumes/) | Deploy the Dockerfile, create one volume, mount it at `/data` in `fly.toml`, set `DATA_DIR=/data`, and store `APP_PASSWORD` with `fly secrets set`. Keep one Machine unless the app is redesigned for replicated storage. |

Persistent-volume snapshots are useful, but keep a separate periodic copy of `prepricing.db` and the `uploads/` directory as a backup.
