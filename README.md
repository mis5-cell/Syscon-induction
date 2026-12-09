# Syscon Wires – self-paced induction

Flask app: serves the course (`index.html`), records each joiner's progress, and gives HR a password-protected page (`/hr`).

- Joiners register with name + employee code + a 4-digit PIN (the PIN lets them resume on another device).
- HR opens `/hr` and logs in with `HR_PASSWORD`. CSV download included.
- Quiz marking happens in the browser (honour system); the server records which modules were finished and when.

## Run on the laptop
    pip install -r requirements.txt
    set HR_PASSWORD=choose-something        (PowerShell: $env:HR_PASSWORD="choose-something")
    python app.py                           -> http://localhost:5004
Without DATABASE_URL it uses a local file `induction.db`. Tests: `python -m pytest`.

## Deploy on Render (free)
Render's free web service has no permanent disk, so progress must live in a separate free Postgres:

1. Make a free database at https://neon.tech (any region, e.g. Singapore/Mumbai-nearest). Copy its **connection string** (starts with `postgresql://`).
2. Push this folder to a **private** GitHub repo.
3. Render > New > Blueprint (or Web Service) > pick the repo. `render.yaml` sets the build/start commands.
4. In Render > Environment set:
   - `DATABASE_URL` = the Neon connection string
   - `HR_PASSWORD`  = the password HR will use
   (`SECRET_KEY` is generated automatically.)
5. Deploy. Course: `https://<name>.onrender.com/`  HR: `https://<name>.onrender.com/hr`

Notes
- Free services sleep after ~15 minutes idle; the first visit afterwards takes about 30-60 seconds. Progress is safe (it is in Neon, not on Render).
- Changes: edit, push to GitHub, press "Manual Deploy" on Render (autoDeploy is off).
- Never commit `HR_PASSWORD` or the Neon string; they live only in Render's Environment.
