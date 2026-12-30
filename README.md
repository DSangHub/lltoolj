# LLTOOLJ.com | Full-stack MVP

Consumer-first property research gateway for **Loans, Liens, Taxes & Judgments**, with seller badges and downloadable reports.

## Run locally

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Replace ADMIN_TOKEN with a unique long secret, then load settings:
set -a; source .env; set +a
uvicorn app:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000. The root index.html is a static landing-page preview; order creation and all other functions require the FastAPI service. FastAPI serves the dynamic landing page at / and /index.html.

## Deployment

Run `uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}` on a Python host with persistent storage for DATABASE_PATH. SQLite is appropriate for a single-instance MVP, not an ephemeral serverless filesystem. Set PUBLIC_URL to the HTTPS service origin, a strong ADMIN_TOKEN, and configure Stripe secret and webhook signing keys. Register /stripe/webhook for checkout.session.completed and checkout.session.async_payment_succeeded. Start in Stripe test mode. Price defaults to $69 USD.

Research is entered manually by staff using /admin?admin_token=YOUR_SECRET (MVP only; replace query-token admin access with secure login before public launch). Findings need dated official sources; eligible paid orders may receive a 30-day, evidence-limited badge. Reports are not title insurance or guarantees. No automated county/court searches or transactional email delivery are connected.

## Seller certificates and sharing
Eligible paid orders can publish a public records-reviewed badge and download a PDF certificate with a QR verification link. Publishing is optional and can be disabled by the order holder. Updating findings withdraws the existing public badge; expiration also makes the public page inactive. Configure PUBLIC_URL with the real HTTPS origin before issuing certificates. The certificate documents a limited records review, not seller identity, ownership, clear title, or payoff amounts. TitleFlex and other automated data providers are not connected yet.
