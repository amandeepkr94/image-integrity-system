# IIADS frontend

React, Vite, and Tailwind CSS dashboard for the Image Integrity & Authenticity Detection System.

Install Node.js 20.19.x or 22.12+ with npm. Start the backend using the [project setup guide](../README.md), then run these commands from `frontend/`:

```sh
npm ci
npm run dev
```

Open <http://localhost:5173>. Vite proxies `/api` and `/static` to `http://127.0.0.1:8000`. Use `npm run lint` to check the source and `npm run build` to generate the production files in `dist/`. See the project setup guide for Docker and deployment configuration.
