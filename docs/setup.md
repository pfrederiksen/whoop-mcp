# Setup — WHOOP Developer App Registration

To use `whoop-mcp`, you need your own WHOOP Developer App credentials (`WHOOP_CLIENT_ID` and `WHOOP_CLIENT_SECRET`). Registration is free for personal use.

## Step-by-step

1. Go to **[https://developer-dashboard.whoop.com](https://developer-dashboard.whoop.com)** and sign in with your WHOOP account.
2. If prompted, **create a Team** (for personal self-hosting, any team name works).
3. Click **Create App** and fill in the form:
   - **App Name**: e.g. `Personal WHOOP MCP`
   - **Logo**: optional
   - **Contact**: your contact details
   - **Privacy Policy URL**: required by the form — for a personal self-hosted instance you may use your repository URL (e.g. `https://github.com/pfrederiksen/whoop-mcp`).
   - **Redirect URIs**: add `http://localhost:8765/callback` (recommended; works both locally and in headless/Docker `--paste` mode). You can also add an HTTPS URL on your own host if you prefer — see [docs/oauth.md](oauth.md).
   - **Scopes**: select all of the following:
     - `read:recovery`
     - `read:cycles`
     - `read:sleep`
     - `read:workout`
     - `read:profile`
     - `read:body_measurement`
     - `offline` *(required so WHOOP issues a refresh token)*
4. Save the app and copy the generated **Client ID** and **Client Secret**.

## Storing credentials safely

Put your credentials in a mode-`600` `.env` file (never commit them to git and never paste them into chat):

```bash
cp .env.example .env
chmod 600 .env
```

Edit `.env` and fill in `WHOOP_CLIENT_ID` and `WHOOP_CLIENT_SECRET`:

```dotenv
WHOOP_CLIENT_ID=your-client-id
WHOOP_CLIENT_SECRET=your-client-secret
WHOOP_REDIRECT_URI=http://localhost:8765/callback
```

Next, complete the one-time OAuth login in [docs/oauth.md](oauth.md).
