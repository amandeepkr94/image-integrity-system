# Image Integrity & Authenticity Detection System (IIADS)

IIADS is a multi-layer image-forensics application with a FastAPI backend and a React frontend. It includes 13 analysis modules and a separate metadata-consistency check. Results are indicators for human review; they are not proof that an image is authentic or forged.

## Clone and run with Docker (recommended)

Install **Git** and **Docker Desktop** (with Docker Compose v2.24 or newer). Docker installs the app's Python and Node dependencies and required Linux system tools inside containers; you do not need to install Python, Node.js, PostgreSQL, Redis, or the forensic binaries on the host for this method.

```powershell
git clone https://github.com/YOUR-ACCOUNT/image-integrity-system.git
cd image-integrity-system
docker compose up -d --build
```

Replace `YOUR-ACCOUNT` with the GitHub user or organization that owns the repository. Open <http://localhost:3000>. The backend health endpoint is <http://localhost:8000/api/health>. On a fresh database, sign in as `admin` unless you configured a different `ADMIN_USERNAME`. If `ADMIN_PASSWORD` is empty, the backend generates a password and logs it once when it creates the account. View it with:

```powershell
docker compose logs backend
```

Stop the services with `docker compose down`. `docker compose down -v` also deletes the local database and stored cases. The Compose file is intended for local/demo use and contains development database credentials; configure production secrets, HTTPS, CORS, and secure cookies before deploying publicly.

## Run locally without Docker

Install **Git**, **Python 3.11 or 3.12**, and **Node.js 20.19.x or 22.12+**, with **npm**. PostgreSQL and Redis are not required for the default local setup: SQLite stores application data and sessions. Without Redis, the cache uses an in-process fallback.

Clone the repository using the commands above, then open two PowerShell terminals at the project root.

### Backend (PowerShell terminal 1)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
python run_server.py
```

If PowerShell blocks activation, either allow scripts for your user with `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` or run `.venv\Scripts\python.exe` instead of `python`. The API runs at <http://127.0.0.1:8000>; check <http://127.0.0.1:8000/api/health>.

### Frontend (PowerShell terminal 2)

From the cloned repository root:

```powershell
cd frontend
npm ci
npm run dev
```

Open <http://localhost:5173>. Vite proxies `/api` and `/static` to the local backend. Use the first-run admin password shown in the backend terminal/logs.

### Dependencies and optional tools

Python packages are pinned in `backend/requirements.txt`; install them with `python -m pip install -r requirements.txt`. These include FastAPI/Uvicorn, SQLAlchemy, Pillow/pillow-heif, OpenCV, NumPy/SciPy, jpeglib, StegoVeritas, ImageHash, exifread, defusedxml, geopy, ReportLab, python-multipart, requests, python-dotenv, bcrypt, PostgreSQL driver, Redis client, python-magic, and pytesseract. Do not install them one by one unless you have a specific reason; the requirements file is the authoritative list.

Frontend packages are declared in `frontend/package.json` and locked in `frontend/package-lock.json`. `npm ci` installs React, React DOM, Vite, Axios, Tailwind CSS, and the related build/lint plugins.

Tesseract OCR (with English language data) and optional forensic utilities such as ExifTool, Binwalk, Steghide, zsteg, 7-Zip, Foremost, Ruby, Java, and binutils add capabilities to particular analysis modules. They are not required for core app startup. Missing optional binaries make the related analysis unavailable. The Docker image installs its Linux system tools automatically; on Windows you may install Tesseract separately and set `TESSERACT_CMD` in your local `backend/.env` if it is not on PATH.

## Run the project checks

With the dependencies installed, run the backend suite from `backend/`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

From `frontend/`, run:

```powershell
npm run lint
npm run build
```

## Configuration and API keys

`backend/.env.example` is the template for local backend configuration. Copy it to `backend/.env`; basic local startup does not require external provider keys. Optional integrations can use `SERPAPI_KEY`, `TINEYE_API_KEY`/`TINEYE_API_SECRET`, `PIMEYES_API_KEY`/`PIMEYES_API_URL`, `MOBILEAPI_KEY`, `SIGHTENGINE_API_USER`/`SIGHTENGINE_API_SECRET`, and `GOOGLE_MAPS_API_KEY`. Keep provider secrets in the backend environment only.

For a separately deployed frontend, set `VITE_API_BASE_URL` in `frontend/.env` to the deployed backend origin and configure backend `CORS_ORIGINS` to allow the frontend origin. This URL is visible to browsers; never put credentials in it. `VITE_GOOGLE_MAPS_API_KEY`, if used, is also browser-visible and should be restricted by referrer/API in the provider console. `PUBLIC_BASE_URL` is an optional public backend origin for provider workflows that must fetch an image. For HTTPS deployment set `SESSION_COOKIE_SECURE=true` and use strong host-managed secrets and an `ADMIN_PASSWORD`.

GitHub stores source and documentation; it does not run or host this backend API. Deploy the backend separately to use it outside local development.

## GitHub upload checklist

1. Create a new, empty repository on GitHub (do not auto-create another README, license, or `.gitignore` if uploading this package).
2. Extract the ZIP and open the extracted project folder. Upload the files and folders inside it, or use Git from that folder:

   ```powershell
   git init
   git add .
   git status --short
   git commit -m "Add IIADS source"
   git branch -M main
   git remote add origin https://github.com/YOUR-ACCOUNT/image-integrity-system.git
   git push -u origin main
   ```

3. Review `git status --short` before committing. Never commit populated `.env` files, API keys/passwords, database files, private case images, generated reports, or deployment-specific host URLs. `.gitignore` excludes common local/runtime files but does not replace reviewing the staged file list.

## Project layout

- `backend/`: FastAPI API, analysis services, tests, Python requirements, and Dockerfile.
- `frontend/`: React/Vite interface, npm lockfile, and Dockerfile.
- `docker-compose.yml`: local multi-service stack (PostgreSQL, Redis, backend, frontend).
