# Week Kitchen

Type what you feel like eating. Get a week of meals, and every ingredient a
mainstream grocery stocks loaded into one Instacart cart — in a single step.
Anything that needs an African market gets listed separately, to buy in person.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env      # then fill in your keys
uvicorn server:app --reload
```

Open http://127.0.0.1:8000

## The two keys

**`ANTHROPIC_API_KEY`** — from console.anthropic.com. Does the meal planning.

**`INSTACART_API_KEY`** — from Instacart's developer platform. Sign-up requires
being 18+ and a US or Canada resident. A development key comes quickly; a
production key averages 30–40 days.

Neither is a password. The Instacart key can only create shopping-list pages.
It cannot read your account, see your orders, or spend your money, and you can
revoke it from the dashboard without touching anything else. That's the whole
reason this design works and password automation doesn't.

Both keys live in `.env`, which is gitignored. They stay on your machine and
are only ever sent to Anthropic and Instacart respectively — never to the
browser. If you deploy this anywhere public, put it behind a login first.

## Check your area first

Before investing time, see which stores Instacart can actually shop near you:

```bash
curl "http://127.0.0.1:8000/api/retailers?postal_code=50701"
```

If Hy-Vee or Fareway come back, you're in business. If the list is thin, the
planner still works fine — just use the printed list instead of the cart button.

Each store in that list has a `retailer_key`. Pick one in the Store dropdown
and the cart opens straight in that store instead of a store picker. Set
`INSTACART_RETAILER_KEY` in `.env` to make the choice stick as the default.

## How far "automatic" goes

One question in, a loaded cart out. `POST /api/shop` plans the week, builds the
Instacart cart, and hands back a link with every item already in it.

The last tap is yours, and that's a limit of Instacart's API, not this code.
The Developer Platform can create shopping-list pages; it has no endpoint that
writes into a logged-in shopper's cart. So the link lands you on a page holding
your whole list — pick your store (or skip that with `retailer_key`), tap add,
check out. The alternative would be driving instacart.com with your password,
which breaks whenever their markup changes and violates their terms. Not worth it.

## Endpoints

| Route | Does |
|---|---|
| `POST /api/shop` | The whole thing: plans the week and returns a cart link |
| `POST /api/plan` | Just the meals and deduplicated ingredients |
| `POST /api/cart` | Just the cart, from a list you already have |
| `GET /api/retailers` | Which stores are shoppable near a postal code |

`/api/shop` never fails you halfway: if Instacart is down or your key isn't
approved yet, you still get the plan and the list back, with `cart_error` saying
what went wrong.

## Adjusting it

The planner's rules are in `PLANNER_PROMPT` in `server.py` — plain English,
edit freely. It currently assumes no leavened bread, no added sugar, no meat
substitutes, one pot at a time, and a heavy bias toward East African home
cooking. Change any of that by rewriting the sentence.

Ingredient units are constrained to Instacart's supported list by the `Unit`
type in `server.py`, so the model can't invent one that silently breaks quantity
matching. Claude returns the plan through structured outputs, so a malformed
response isn't a failure mode anymore.
