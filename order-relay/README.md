# Keep the order and quote webhooks private (about 10 minutes, free)

Until this is set up, the two Tech Automation webhook links are in the shop's public `data/config.json`, so anyone could send fake orders (each one texts you and costs a small fee). This worker holds the links secretly and only accepts orders from your shop.

## 1. Make new webhook links (the old ones have been public, so replace them)
In Tech Automation → Automation → Workflows:
1. **Shop order alert (shop.tonystechsupport.com.au)**: open the Inbound Webhook trigger and create a new URL (or re-add the trigger). Copy it.
2. **Shop quote request email**: do the same. Copy it.
Publish both workflows, then delete the old triggers so the old links stop working.

## 2. Cloudflare Worker (same account as the card-payments worker, if you set that up)
1. **Workers & Pages → Create → Create Worker**. Name it `tts-shop-orders` and click **Deploy**.
2. **Edit code**, delete the sample, paste in everything from `worker.js`, **Deploy**.
3. **Settings → Variables and Secrets**, add:
   - `ORDER_WEBHOOK` (type **Secret**): the new order-alert link
   - `QUOTE_WEBHOOK` (type **Secret**): the new quote-email link
   - `SHOP_URL` (type **Text**): `https://shop.tonystechsupport.com.au`
4. Copy the worker's address, e.g. `https://tts-shop-orders.yourname.workers.dev`.
5. Optional but sensible: **Security → WAF → Rate limiting rules**, limit `/order` and `/quote` to about 10 requests per minute per IP.

## 3. Switch the shop over
In `config.json` set:
- `orders.relayUrl` to the worker address,
- `orders.webhookUrl` and `quotes.webhookUrl` to empty (`""`).

Commit. After the next build, place a test order and a test quote request and check the text and email arrive. The shop only uses the relay when `relayUrl` is set, so nothing changes until you do step 3.
