# PYQ Interview Tracker (Google sign-in + LeetCode verification)

## Run
    pip install -r requirements.txt
    copy .env.example to .env and fill it in
    python app.py            # http://localhost:5000

Google Cloud Console -> Credentials -> your OAuth client -> Authorized redirect URIs must contain
`http://localhost:5000/auth/callback` (and your real domain's `/auth/callback` when deployed).

## How it works
- Users sign in with Google, then link LeetCode by pasting their personal code (LC-XXXXXXXX) into their LeetCode Summary.
- Pages `/pyq`, `/pyq/must-solve`, `/pyq/most-repeated` are the same as before, but ticks are saved per user in the database.
- A problem shows a green check and is locked when LeetCode reports an accepted submission for it ("Verified").
  Ticks without a matching submission are "Self-marked" (admin sees them separately).
- LeetCode's public API only returns a user's latest ~20 accepted submissions. Syncs run on login, on the
  "Sync LeetCode" button, and every 15 min in the background, and verified problems are never removed, so verification accumulates.
- Admin (`ADMIN_EMAILS`): `/admin` shows every user, `/admin/user/<id>` shows all 117 problems for that user, `/admin/export.csv` downloads the table.
- If you run several gunicorn workers, set AUTO_SYNC_MINUTES=0 and cron `flask --app app sync-all` instead.
