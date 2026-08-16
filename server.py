"""
Week Kitchen — ask in plain language, get a week of meals and a loaded Instacart cart.

Two API keys live here, server-side, in environment variables. Neither one is
your account password. The Instacart key can only create shopping-list pages;
it cannot read your data, see your orders, or spend your money. You revoke it
from Instacart's dashboard without touching your account.

Run:  uvicorn server:app --reload
Then: http://127.0.0.1:8000
"""

import os
from typing import Literal
from urllib.parse import urlencode, urlparse, parse_qsl, urlunparse

import httpx
from anthropic import AsyncAnthropic, APIStatusError
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv

load_dotenv()

INSTACART_KEY = os.getenv("INSTACART_API_KEY")
# Development server until your production key is approved.
INSTACART_BASE = os.getenv("INSTACART_BASE", "https://connect.dev.instacart.tools")
POSTAL_CODE = os.getenv("POSTAL_CODE", "50701")
# Optional. The store the cart opens in, so it's one tap instead of a store picker.
# Get keys from GET /api/retailers.
RETAILER_KEY = os.getenv("INSTACART_RETAILER_KEY") or None

# Reads ANTHROPIC_API_KEY from the environment.
claude = AsyncAnthropic()

app = FastAPI(title="Week Kitchen")

# Only units Instacart documents. Anything else breaks quantity matching.
Unit = Literal[
    "each", "package", "ounce", "pound",
    "gram", "kilogram", "cup", "tablespoon", "teaspoon",
]

PLANNER_PROMPT = """You plan a week of home cooking for one person in Waterloo, Iowa who grew up in Kenya.

Their constraints:
- Whole foods only. No meat substitutes, no packaged vegetarian products, nothing ultra-processed.
- No leavened bread, no added sugar, no refined flour. Unleavened is fine: ugali, chapati.
- Plant-forward by default. Industrial supermarket meat puts them off. If they ask for meat,
  say to buy it from a halal or Latino butcher and leave it out of the cart entirely.
- Beginner cook. Nothing needing technique, special equipment, or more than one pot at a time.
- Bias hard toward East African home cooking: sukuma wiki, githeri, ndengu, ugali, mukimo,
  kachumbari, roast sweet potato, matoke. These are the foods they miss.

Split every ingredient between two lists:

"line_items" — things a mainstream US grocery stocks. These go into the Instacart cart.
"specialty" — things it genuinely will not have: dried maize for githeri, ndengu, fine white
  maize meal for ugali, cassava, fresh plantain, African greens. These go to S. International
  Market at 822 La Porte Rd. Do not send them there for onions.

Rules for line_items:
- "name" is a search term a grocery would match: "collard greens", not "2 bunches of sukuma".
- Merge duplicates across meals. One entry per ingredient, quantity summed.
- Skip salt and water. Assume they have those.
"""


class Meal(BaseModel):
    name: str
    note: str = Field(description="One sentence, under 15 words.")
    minutes: int
    batch: bool = Field(description="True if this keeps well for several days.")


class LineItem(BaseModel):
    name: str = Field(description="Plain grocery search term, no brand.")
    quantity: float
    unit: Unit
    display_text: str = Field(description="How to show it in the cart, e.g. '2 bunches'.")


class Specialty(BaseModel):
    item: str
    qty: str
    note: str = Field(description="Why a mainstream grocery won't have it.")


class WeekPlan(BaseModel):
    meals: list[Meal]
    line_items: list[LineItem]
    specialty: list[Specialty]
    plan: str = Field(description="2-3 sentences: what to cook when, batch vs fresh.")


class ShopRequest(BaseModel):
    request: str
    nights: int = 5
    retailer_key: str | None = None


class CartRequest(BaseModel):
    title: str = "Week Kitchen"
    line_items: list[LineItem]
    instructions: list[str] = []
    retailer_key: str | None = None


def _with_retailer(url: str, retailer_key: str | None) -> str:
    """Deep-link the cart page straight into one store, skipping the store picker."""
    if not retailer_key:
        return url
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query))
    query["retailer_key"] = retailer_key
    return urlunparse(parts._replace(query=urlencode(query)))


async def build_plan(req: ShopRequest) -> WeekPlan:
    """Ask Claude for a week of meals and a deduplicated ingredient list."""
    try:
        response = await claude.messages.parse(
            model="claude-opus-5",
            max_tokens=16000,
            messages=[{
                "role": "user",
                "content": f"{PLANNER_PROMPT}\n\nCover {req.nights} nights.\n\nThey said: {req.request}",
            }],
            output_format=WeekPlan,
        )
    except APIStatusError as e:
        raise HTTPException(502, f"Claude returned {e.status_code}: {e.message}")

    if response.stop_reason == "refusal":
        raise HTTPException(502, "Claude declined that request. Try rewording it.")
    if response.parsed_output is None:
        raise HTTPException(502, "Claude didn't return a usable plan. Try rewording the request.")
    return response.parsed_output


async def build_cart(req: CartRequest) -> str:
    """Turn the ingredient list into an Instacart page with everything pre-added."""
    if not INSTACART_KEY:
        raise HTTPException(500, "INSTACART_API_KEY is not set. See .env.example.")
    if not req.line_items:
        raise HTTPException(400, "Nothing to put in the cart.")

    # line_item_measurements is the current field. Top-level quantity/unit are deprecated.
    line_items = [
        {
            "name": i.name,
            "display_text": i.display_text or i.name,
            "line_item_measurements": [{"quantity": i.quantity, "unit": i.unit}],
        }
        for i in req.line_items
    ]

    async with httpx.AsyncClient(timeout=45) as client:
        r = await client.post(
            f"{INSTACART_BASE}/idp/v1/products/products_link",
            headers={
                "Authorization": f"Bearer {INSTACART_KEY}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json={
                "title": req.title,
                "link_type": "shopping_list",
                "expires_in": 7,
                "instructions": req.instructions,
                "line_items": line_items,
                "landing_page_configuration": {"enable_pantry_items": False},
            },
        )

    if r.status_code != 200:
        raise HTTPException(502, f"Instacart returned {r.status_code}: {r.text[:300]}")

    return _with_retailer(r.json()["products_link_url"], req.retailer_key or RETAILER_KEY)


@app.post("/api/shop")
async def shop(req: ShopRequest):
    """One question in, a loaded cart out. Plans the week and builds the cart in one call."""
    plan = await build_plan(req)

    result = plan.model_dump()
    result["cart_url"] = None
    result["cart_error"] = None

    # A cart failure shouldn't cost you the plan — hand back the printed list either way.
    try:
        result["cart_url"] = await build_cart(CartRequest(
            title=f"Week Kitchen — {req.nights} nights",
            line_items=plan.line_items,
            instructions=[plan.plan] if plan.plan else [],
            retailer_key=req.retailer_key,
        ))
    except HTTPException as e:
        result["cart_error"] = e.detail

    return result


@app.post("/api/plan")
async def plan(req: ShopRequest):
    """Just the meal plan and ingredient list, no cart."""
    return await build_plan(req)


@app.post("/api/cart")
async def cart(req: CartRequest):
    """Just the cart, from an ingredient list you already have."""
    return {"url": await build_cart(req)}


@app.get("/api/retailers")
async def retailers(postal_code: str | None = None):
    """Which stores Instacart can actually shop near you. Run this first."""
    if not INSTACART_KEY:
        raise HTTPException(500, "INSTACART_API_KEY is not set. See .env.example.")

    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(
            f"{INSTACART_BASE}/idp/v1/retailers",
            headers={"Authorization": f"Bearer {INSTACART_KEY}", "Accept": "application/json"},
            params={"postal_code": postal_code or POSTAL_CODE, "country_code": "US"},
        )

    if r.status_code != 200:
        raise HTTPException(502, f"Instacart returned {r.status_code}: {r.text[:300]}")

    return {"default_retailer_key": RETAILER_KEY, "postal_code": postal_code or POSTAL_CODE, **r.json()}


app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def index():
    return FileResponse("static/index.html")
