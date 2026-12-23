import csv
import io
import os
import sqlite3
import uuid
from functools import wraps
from flask import (
    Flask,
    Response,
    flash,
    redirect,
    render_template_string,
    request,
    send_from_directory,
    session,
    url_for,
)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-change-me")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "change-admin-pass")

BASE_DIR = "/var/data" if os.path.isdir("/var/data") and os.access("/var/data", os.W_OK) else "."
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "store.db"))
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))
os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)

ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".webp"}
CATEGORIES = [
    "All",
    "Warning Lights",
    "Radios & Comms",
    "Weather Sensors",
    "Mounts & Power",
    "Recovery & Safety",
]
FITMENTS = [
    "All Fitments",
    "12V Cigarette Plug",
    "Hardwire",
    "Roof-Rack / Magnetic",
    "Handheld / Portable",
]


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Warning Lights',
                fitment TEXT NOT NULL DEFAULT '12V Cigarette Plug',
                batch_tag TEXT DEFAULT '',
                badge TEXT DEFAULT '',
                rating REAL NOT NULL DEFAULT 4.8,
                review_count INTEGER NOT NULL DEFAULT 24,
                price_cents INTEGER NOT NULL,
                supplier_cost_cents INTEGER NOT NULL DEFAULT 0,
                description TEXT NOT NULL,
                image_name TEXT,
                supplier_name TEXT,
                supplier_url TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                archived INTEGER NOT NULL DEFAULT 0,
                vault_locked INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                items_summary TEXT NOT NULL,
                total_cents INTEGER NOT NULL,
                cost_cents INTEGER NOT NULL DEFAULT 0,
                customer_name TEXT NOT NULL,
                customer_email TEXT NOT NULL,
                shipping_address TEXT NOT NULL,
                buyer_notes TEXT DEFAULT '',
                invoice_link TEXT DEFAULT '',
                supplier_order_ref TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'INVOICE_PENDING',
                vault_locked INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                qty INTEGER NOT NULL,
                FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE RESTRICT,
                FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE RESTRICT
            )
            """
        )
        # Safe column migration if upgrading an existing store.db
        p_cols = {r["name"] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
        if "vault_locked" not in p_cols:
            conn.execute("ALTER TABLE products ADD COLUMN vault_locked INTEGER NOT NULL DEFAULT 1")
        o_cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
        if "vault_locked" not in o_cols:
            conn.execute("ALTER TABLE orders ADD COLUMN vault_locked INTEGER NOT NULL DEFAULT 1")


init_db()


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)

    return wrapper


def get_cart():
    return session.get("cart", {})


def cart_count():
    return sum(int(q) for q in get_cart().values())


def format_price(cents):
    return f"<sup>$</sup>{cents // 100}<sup>{cents % 100:02d}</sup>"


def stars_html(rating):
    full = int(round(rating))
    return "★" * full + "☆" * (5 - full)


def build_invoice_templates(order):
    total_str = f"${order['total_cents']/100:.2f}"
    link = order["invoice_link"] or "[paste Square/PayPal invoice link]"
    items_flat = "; ".join(
        line.split(" | ")[0] for line in (order["items_summary"] or "").splitlines() if line.strip()
    )
    email_draft = (
        f"Subject: Vortex Ghost Chase Supply Invoice - Order #{order['id']}\n\n"
        f"Hi {order['customer_name']},\n\n"
        f"Your manual invoice request (#{order['id']}) is ready:\n"
        f"{order['items_summary']}\n"
        f"Total: {total_str}\n"
        f"Ship To: {order['shipping_address']}\n"
        f"Pay here: {link}\n\n"
        f"Once paid, we queue your 3rd-party fulfillment and update tracking."
    )
    sms_draft = (
        f"Vortex Ghost Order #{order['id']} ({total_str}) for {items_flat}: "
        f"pay here {link} then we'll ship to {order['shipping_address']}."
    )
    dm_draft = (
        f"Hey {order['customer_name']} - got your Vortex Ghost invoice request #{order['id']} "
        f"({total_str}). Link: {link} | Tracking ref: {order['supplier_order_ref'] or 'pending'}"
    )
    return email_draft, sms_draft, dm_draft


BASE_HTML = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vortex Ghost Supply | Severe Weather &amp; Storm Chasing Gear</title>
<style>
  :root {
    --nav-dark: #131921; --nav-sub: #232f3e; --accent: #febd69; --accent-hover: #f3a847;
    --btn-yellow: #ffd814; --btn-yellow-hover: #f7ca00; --btn-orange: #ffa41c;
    --bg-page: #eaeded; --card-bg: #ffffff; --text-main: #0f1111; --text-muted: #565959;
    --link-blue: #007185; --green-stock: #007600; --border: #d5d9d9; --danger: #b12704;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: Arial, Helvetica, sans-serif; background: var(--bg-page); color: var(--text-main); }
  a { color: var(--link-blue); text-decoration: none; }
  a:hover { text-decoration: underline; color: #c7511f; }
  .topbar { background: var(--nav-dark); color: #fff; padding: 10px 18px; display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
  .logo { color: #fff; font-size: 20px; font-weight: 800; display: flex; flex-direction: column; line-height: 1.05; }
  .logo span { font-size: 11px; color: var(--accent); font-weight: 600; }
  .logo:hover { text-decoration: none; color: #fff; }
  .search-form { flex: 1; min-width: 240px; display: flex; height: 40px; border-radius: 6px; overflow: hidden; }
  .search-form select { background: #f3f3f3; border: none; border-right: 1px solid #cdcdcd; padding: 0 8px; font-size: 12px; color: #333; max-width: 145px; }
  .search-form input { flex: 1; border: none; padding: 0 12px; font-size: 14px; outline: none; }
  .search-form button { background: var(--accent); border: none; padding: 0 16px; font-weight: 700; cursor: pointer; color: #111; }
  .search-form button:hover { background: var(--accent-hover); }
  .nav-links { display: flex; align-items: center; gap: 16px; font-size: 13px; }
  .nav-item { color: #fff; display: flex; flex-direction: column; line-height: 1.2; }
  .nav-item small { font-size: 11px; color: #ccc; }
  .cart-pill { display: flex; align-items: center; gap: 6px; font-weight: 700; color: #fff; font-size: 14px; }
  .cart-badge { background: var(--accent); color: #111; padding: 2px 7px; border-radius: 12px; font-size: 13px; font-weight: 800; }
  .subnav { background: var(--nav-sub); color: #fff; padding: 7px 18px; display: flex; gap: 16px; overflow-x: auto; font-size: 13px; }
  .subnav a { color: #fff; white-space: nowrap; padding: 2px 6px; border-radius: 2px; }
  .subnav a.active, .subnav a:hover { outline: 1px solid #fff; text-decoration: none; color: #fff; }
  .hero { background: linear-gradient(135deg, #1b263b 0%, #0d1b2a 100%); color: #fff; padding: 22px 24px; }
  .hero-inner { max-width: 1320px; margin: 0 auto; }
  .hero h1 { margin: 0 0 6px; font-size: 22px; }
  .hero p { margin: 0; color: #cbd5e1; font-size: 14px; }
  .container { max-width: 1320px; margin: 18px auto; padding: 0 16px; }
  .flash { background: #fff; border-left: 4px solid #007600; padding: 12px 16px; margin-bottom: 16px; border-radius: 4px; font-size: 14px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 16px; }
  .p-card { background: var(--card-bg); border: 1px solid var(--border); border-radius: 4px; padding: 14px; display: flex; flex-direction: column; justify-content: space-between; position: relative; }
  .badge-ribbon { position: absolute; top: 0; left: 0; background: #232f3e; color: #fff; font-size: 11px; font-weight: 700; padding: 4px 10px; border-bottom-right-radius: 6px; }
  .badge-ribbon span { color: var(--accent); }
  .batch-pill { display: inline-block; background: #eef4f8; color: #1b365d; border: 1px solid #c6d6e5; font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 3px; margin-bottom: 6px; }
  .vault-pill { display: inline-block; background: #131921; color: #febd69; font-size: 10px; font-weight: 700; padding: 2px 6px; border-radius: 3px; }
  .img-box { width: 100%; height: 190px; background: #f7f8f8; display: flex; align-items: center; justify-content: center; margin-bottom: 10px; border-radius: 2px; overflow: hidden; }
  .img-box img { max-width: 100%; max-height: 100%; object-fit: contain; }
  .cat-tag { font-size: 11px; color: var(--text-muted); text-transform: uppercase; }
  .p-title { font-size: 15px; font-weight: 600; color: var(--text-main); margin: 4px 0 6px; display: block; }
  .rating { font-size: 13px; color: #ffa41c; margin-bottom: 6px; }
  .rating span { color: var(--link-blue); font-size: 12px; margin-left: 4px; }
  .price { font-size: 24px; font-weight: 500; margin: 4px 0; }
  .price sup { font-size: 12px; top: -0.6em; }
  .stock { font-size: 12px; color: var(--green-stock); font-weight: 600; margin-bottom: 6px; }
  .p-desc { font-size: 13px; color: var(--text-muted); margin: 0 0 12px; }
  .btn-yellow { background: var(--btn-yellow); border: 1px solid #fcd200; border-radius: 20px; padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer; width: 100%; color: #0f1111; }
  .btn-yellow:hover { background: var(--btn-yellow-hover); }
  .btn-orange { background: var(--btn-orange); border: 1px solid #ff8f00; border-radius: 20px; padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer; width: 100%; color: #0f1111; margin-top: 6px; }
  .btn-dark { background: #232f3e; color: #fff; border: none; border-radius: 4px; padding: 7px 10px; font-weight: 600; cursor: pointer; font-size: 12px; }
  .btn-copy { background: #eef4f8; color: #1b365d; border: 1px solid #8fa8c2; border-radius: 4px; padding: 4px 8px; font-weight: 600; cursor: pointer; font-size: 11px; }
  .btn-danger { background: #fff; color: var(--danger); border: 1px solid var(--danger); border-radius: 4px; padding: 7px 10px; font-weight: 600; cursor: pointer; font-size: 12px; }
  .actions-row { display: flex; gap: 6px; flex-wrap: wrap; }
  .box { background: #fff; border: 1px solid var(--border); border-radius: 4px; padding: 18px; margin-bottom: 18px; }
  input.field, textarea.field, select.field { width: 100%; padding: 8px 10px; border: 1px solid #888c8c; border-radius: 4px; margin: 5px 0 10px; font-size: 14px; }
  .cart-layout { display: grid; grid-template-columns: 1fr 360px; gap: 18px; align-items: start; }
  @media (max-width: 820px) { .cart-layout { grid-template-columns: 1fr; } }
  .cart-row { display: flex; gap: 14px; border-bottom: 1px solid var(--border); padding: 14px 0; align-items: center; }
  .cart-row img { width: 80px; height: 80px; object-fit: contain; background: #f7f8f8; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { border-bottom: 1px solid var(--border); padding: 10px 8px; text-align: left; vertical-align: top; }
  th { background: #f7f8f8; }
  .tpl-box { margin-top: 8px; border-top: 1px dashed var(--border); padding-top: 6px; }
  .tpl-head { display: flex; justify-content: space-between; align-items: center; font-size: 11px; font-weight: 700; color: #333; margin-top: 6px; }
  pre.draft { background: #f7f8f8; border: 1px solid var(--border); padding: 8px; border-radius: 4px; font-size: 11px; white-space: pre-wrap; margin: 4px 0 0; }
</style>
</head>
<body>
<header class="topbar">
  <a href="/" class="logo">VORTEX GHOST<span>CHASE SUPPLY</span></a>
  <form class="search-form" method="get" action="/">
    <select name="category">
      {% for c in categories %}
        <option value="{{ c }}" {% if active_cat == c %}selected{% endif %}>{{ c }}</option>
      {% endfor %}
    </select>
    <select name="fitment">
      {% for f in fitments %}
        <option value="{{ f }}" {% if active_fitment == f %}selected{% endif %}>{{ f }}</option>
      {% endfor %}
    </select>
    <input type="text" name="q" value="{{ search_q }}" placeholder="Search beacons, mounts, radios, weather meters...">
    <button type="submit">Search</button>
  </form>
  <div class="nav-links">
    <a href="/track" class="nav-item"><small>Status</small><strong>Track Order</strong></a>
    <a href="/admin" class="nav-item"><small>Fulfillment</small><strong>Seller Portal</strong></a>
    <a href="/cart" class="cart-pill"><span class="cart-badge">{{ cart_count }}</span><span>Cart</span></a>
  </div>
</header>
<nav class="subnav">
  {% for c in categories %}
    <a href="/?category={{ c|urlencode }}" class="{% if active_cat == c %}active{% endif %}">{{ c }}</a>
  {% endfor %}
</nav>
{% if show_hero %}
<section class="hero"><div class="hero-inner">
  <h1>Field-Tested Severe Weather &amp; Storm Chasing Equipment</h1>
  <p>Vault-locked products &amp; customer orders, vehicle fitment filters, and manual invoice dispatch.</p>
</div></section>
{% endif %}
<main class="container">
  {% for m in get_flashed_messages() %}<div class="flash">{{ m }}</div>{% endfor %}
  {{ body|safe }}
</main>
<script>
function copyDraft(id, btn) {
  const el = document.getElementById(id);
  if (!el) return;
  navigator.clipboard.writeText(el.innerText).then(() => {
    const prev = btn.innerText;
    btn.innerText = "Copied";
    setTimeout(() => { btn.innerText = prev; }, 1200);
  });
}
</script>
</body>
</html>
"""


def render_page(body, active_cat="All", active_fitment="All Fitments", search_q="", show_hero=False):
    return render_template_string(
        BASE_HTML,
        body=body,
        categories=CATEGORIES,
        fitments=FITMENTS,
        active_cat=active_cat,
        active_fitment=active_fitment,
        search_q=search_q,
        cart_count=cart_count(),
        show_hero=show_hero,
    )


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_DIR, filename)


@app.route("/")
def index():
    cat = request.args.get("category", "All")
    fitment = request.args.get("fitment", "All Fitments")
    q = request.args.get("q", "").strip()

    sql = "SELECT * FROM products WHERE active=1 AND archived=0"
    params = []
    if cat and cat != "All":
        sql += " AND category=?"
        params.append(cat)
    if fitment and fitment != "All Fitments":
        sql += " AND fitment=?"
        params.append(fitment)
    if q:
        sql += " AND (name LIKE ? OR description LIKE ? OR batch_tag LIKE ?)"
        params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
    sql += " ORDER BY id DESC"

    with db() as conn:
        products = conn.execute(sql, params).fetchall()

    cards = []
    for p in products:
        ribbon = f'<div class="badge-ribbon">Vortex <span>{p["badge"]}</span></div>' if p["badge"] else ""
        batch_html = f'<div class="batch-pill">{p["batch_tag"]}</div>' if p["batch_tag"] else ""
        img = (
            f'<img src="{url_for("uploaded_file", filename=p["image_name"])}" alt="{p["name"]}">'
            if p["image_name"]
            else '<span style="color:#888;font-size:12px">No Image</span>'
        )
        desc = p["description"][:110] + ("..." if len(p["description"]) > 110 else "")
        cards.append(
            f"""
            <div class="p-card">{ribbon}
              <div>
                <a href="/product/{p['id']}" class="img-box">{img}</a>
                {batch_html}
                <div class="cat-tag">{p['category']} · {p['fitment']}</div>
                <a href="/product/{p['id']}" class="p-title">{p['name']}</a>
                <div class="rating">{stars_html(p['rating'])} <span>({p['review_count']})</span></div>
                <div class="price">{format_price(p['price_cents'])}</div>
                <div class="stock">In Stock · Manual Invoice Dispatch</div>
                <p class="p-desc">{desc}</p>
              </div>
              <div>
                <form method="post" action="/cart/add">
                  <input type="hidden" name="product_id" value="{p['id']}">
                  <input type="hidden" name="qty" value="1">
                  <button type="submit" class="btn-yellow">Add to Cart</button>
                </form>
                <form method="post" action="/cart/add">
                  <input type="hidden" name="product_id" value="{p['id']}">
                  <input type="hidden" name="qty" value="1">
                  <input type="hidden" name="buy_now" value="1">
                  <button type="submit" class="btn-orange">Request Invoice</button>
                </form>
              </div>
            </div>
            """
        )

    body = f'<div class="grid">{"".join(cards) or "<div class=box>No products matched your filters.</div>"}</div>'
    return render_page(
        body,
        active_cat=cat,
        active_fitment=fitment,
        search_q=q,
        show_hero=(not q and cat == "All" and fitment == "All Fitments"),
    )


@app.route("/product/<int:pid>")
def product_detail(pid):
    with db() as conn:
        p = conn.execute("SELECT * FROM products WHERE id=? AND active=1 AND archived=0", (pid,)).fetchone()
    if not p:
        flash("Product not found.")
        return redirect(url_for("index"))
    img = (
        f'<img src="{url_for("uploaded_file", filename=p["image_name"])}" style="max-width:100%;max-height:360px;object-fit:contain">'
        if p["image_name"]
        else "No Image"
    )
    batch_html = f'<div class="batch-pill">{p["batch_tag"]}</div>' if p["batch_tag"] else ""
    body = f"""
    <div style="margin-bottom:12px"><a href="/">‹ Back to results</a></div>
    <div class="box" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:24px">
      <div style="background:#f7f8f8;padding:20px;text-align:center">{img}</div>
      <div>
        {batch_html}
        <div class="cat-tag">{p['category']} · Fitment: {p['fitment']}</div>
        <h1 style="margin:6px 0 8px;font-size:22px">{p['name']}</h1>
        <div class="rating">{stars_html(p['rating'])} <span>{p['rating']} ({p['review_count']} ratings)</span></div>
        <div class="price">{format_price(p['price_cents'])}</div>
        <div class="stock">In Stock · Manual Invoice Dispatch</div>
        <p style="line-height:1.5;font-size:14px">{p['description']}</p>
        <form method="post" action="/cart/add" style="max-width:260px">
          <input type="hidden" name="product_id" value="{p['id']}">
          <label>Quantity:</label>
          <input type="number" name="qty" value="1" min="1" max="20" class="field">
          <button type="submit" class="btn-yellow">Add to Cart</button>
          <button type="submit" name="buy_now" value="1" class="btn-orange">Request Invoice</button>
        </form>
      </div>
    </div>
    """
    return render_page(body)


@app.route("/cart/add", methods=["POST"])
def cart_add():
    pid = str(int(request.form["product_id"]))
    qty = max(1, int(request.form.get("qty", 1)))
    cart = get_cart()
    cart[pid] = int(cart.get(pid, 0)) + qty
    session["cart"] = cart
    if request.form.get("buy_now"):
        return redirect(url_for("cart_view"))
    flash("Added to Cart.")
    return redirect(request.referrer or url_for("index"))


@app.route("/cart/remove/<pid>", methods=["POST"])
def cart_remove(pid):
    cart = get_cart()
    cart.pop(str(pid), None)
    session["cart"] = cart
    return redirect(url_for("cart_view"))


@app.route("/cart")
def cart_view():
    cart = get_cart()
    rows = []
    subtotal = 0

    with db() as conn:
        for pid, qty in cart.items():
            p = conn.execute(
                "SELECT * FROM products WHERE id=? AND active=1 AND archived=0", (int(pid),)
            ).fetchone()
            if p:
                qty = int(qty)
                line = p["price_cents"] * qty
                subtotal += line
                img = f'<img src="{url_for("uploaded_file", filename=p["image_name"])}">' if p["image_name"] else ""
                rows.append(
                    f"""
                    <div class="cart-row">{img}
                      <div style="flex:1">
                        <strong>{p['name']}</strong>
                        <div class="stock">In Stock · {p['fitment']}</div>
                        <div style="font-size:13px;color:#565959">Qty: {qty} · ${p['price_cents']/100:.2f} each</div>
                        <form method="post" action="/cart/remove/{p['id']}" style="margin-top:6px">
                          <button type="submit" style="background:none;border:none;color:#007185;padding:0;cursor:pointer;font-size:12px">Delete</button>
                        </form>
                      </div>
                      <div style="font-weight:700">${line/100:.2f}</div>
                    </div>
                    """
                )

    if not rows:
        body = '<div class="box"><h2>Your Vortex Ghost Cart is empty</h2><p><a href="/">Browse storm chasing gear</a></p></div>'
        return render_page(body)

    body = f"""
    <div class="cart-layout">
      <div class="box">
        <h2 style="margin-top:0;border-bottom:1px solid #d5d9d9;padding-bottom:10px">Shopping Cart</h2>
        {"".join(rows)}
      </div>
      <div class="box">
        <div style="font-size:18px;margin-bottom:12px">Subtotal ({cart_count()} items): <strong>${subtotal/100:.2f}</strong></div>
        <form method="post" action="/checkout/invoice">
          <label>Full Name</label>
          <input type="text" name="customer_name" class="field" placeholder="Full Name" required>
          <label>Email for Invoice &amp; Tracking</label>
          <input type="email" name="customer_email" class="field" placeholder="you@example.com" required>
          <label>Shipping Address</label>
          <textarea name="shipping_address" rows="3" class="field" placeholder="Street, City, State, ZIP" required></textarea>
          <label>Notes (Optional)</label>
          <input type="text" name="buyer_notes" class="field" placeholder="Vehicle year/model or radio notes">
          <button type="submit" class="btn-yellow">Submit Invoice Request</button>
        </form>
      </div>
    </div>
    """
    return render_page(body)


@app.route("/checkout/invoice", methods=["POST"])
def checkout_invoice():
    cart = get_cart()
    lines = []
    matched = []
    total_cents = 0
    cost_cents = 0

    with db() as conn:
        for pid, qty in cart.items():
            p = conn.execute(
                "SELECT * FROM products WHERE id=? AND active=1 AND archived=0", (int(pid),)
            ).fetchone()
            if p:
                qty = int(qty)
                total_cents += p["price_cents"] * qty
                cost_cents += p["supplier_cost_cents"] * qty
                sup = f" | {p['supplier_url']}" if p["supplier_url"] else ""
                lines.append(f"{p['name']} (x{qty}){sup}")
                matched.append((p["id"], qty))

        if not matched:
            return redirect(url_for("index"))

        cur = conn.execute(
            """
            INSERT INTO orders (items_summary, total_cents, cost_cents, customer_name, customer_email, shipping_address, buyer_notes, status, vault_locked)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'INVOICE_PENDING', 1)
            """,
            (
                "\n".join(lines),
                total_cents,
                cost_cents,
                request.form["customer_name"].strip(),
                request.form["customer_email"].strip(),
                request.form["shipping_address"].strip(),
                request.form.get("buyer_notes", "").strip(),
            ),
        )
        order_id = cur.lastrowid
        for pid, qty in matched:
            conn.execute(
                "INSERT INTO order_items (order_id, product_id, qty) VALUES (?, ?, ?)",
                (order_id, pid, qty),
            )

    session["cart"] = {}
    flash(f"Invoice request #{order_id} submitted and vault-locked! Use Track Order with #{order_id} and your email.")
    return redirect(url_for("index"))


@app.route("/track", methods=["GET", "POST"])
def track_order():
    result_html = ""
    order_id_val = ""
    email_val = ""
    if request.method == "POST":
        order_id_val = request.form.get("order_id", "").strip()
        email_val = request.form.get("email", "").strip().lower()
        if order_id_val.isdigit():
            with db() as conn:
                row = conn.execute(
                    "SELECT id, status, total_cents, invoice_link, supplier_order_ref, created_at FROM orders WHERE id=? AND LOWER(customer_email)=?",
                    (int(order_id_val), email_val),
                ).fetchone()
            if row:
                inv = (
                    f'<p><a href="{row["invoice_link"]}" target="_blank">Open Invoice Payment Link</a></p>'
                    if row["invoice_link"]
                    else "<p>Invoice link not sent yet.</p>"
                )
                ref = f"<p>Tracking / Ref: <strong>{row['supplier_order_ref']}</strong></p>" if row["supplier_order_ref"] else ""
                result_html = (
                    f'<div class="box" style="margin-top:14px">'
                    f'<h3>Order #{row["id"]} · {row["status"]}</h3>'
                    f'<p>Total: <strong>${row["total_cents"]/100:.2f}</strong> · Submitted: {row["created_at"]}</p>'
                    f'{inv}{ref}</div>'
                )
            else:
                result_html = '<div class="box" style="margin-top:14px">No matching order found for that ID and email.</div>'

    body = f"""
    <div class="box" style="max-width:480px;margin:20px auto">
      <h2 style="margin-top:0">Track Your Order</h2>
      <form method="post">
        <label>Order ID</label>
        <input type="text" name="order_id" value="{order_id_val}" class="field" placeholder="e.g. 1" required>
        <label>Email Used at Checkout</label>
        <input type="email" name="email" value="{email_val}" class="field" required>
        <button type="submit" class="btn-yellow">Check Status</button>
      </form>
    </div>
    {result_html}
    """
    return render_page(body)


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if request.form.get("password") == ADMIN_PASSWORD:
            session["is_admin"] = True
            return redirect(url_for("admin"))
        flash("Invalid seller password.")
    body = """
    <div class="box" style="max-width:380px;margin:30px auto">
      <h2 style="margin-top:0">Seller Central Sign-In</h2>
      <form method="post">
        <input type="password" name="password" class="field" placeholder="ADMIN_PASSWORD" required>
        <button type="submit" class="btn-yellow">Sign In</button>
      </form>
    </div>
    """
    return render_page(body)


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    with db() as conn:
        if request.method == "POST":
            name = request.form["name"].strip()
            category = request.form["category"]
            fitment = request.form["fitment"]
            batch_tag = request.form.get("batch_tag", "").strip()
            badge = request.form.get("badge", "").strip()
            price_cents = int(round(float(request.form["price"]) * 100))
            cost_cents = int(round(float(request.form.get("supplier_cost") or 0) * 100))
            desc = request.form["description"].strip()
            sup_name = request.form.get("supplier_name", "").strip()
            sup_url = request.form.get("supplier_url", "").strip()
            img_name = ""
            f = request.files.get("image")
            if f and f.filename:
                ext = os.path.splitext(f.filename)[1].lower()
                if ext in ALLOWED_EXT:
                    fname = f"{uuid.uuid4().hex}{ext}"
                    f.save(os.path.join(UPLOAD_DIR, fname))
                    img_name = fname
            conn.execute(
                """
                INSERT INTO products (name, category, fitment, batch_tag, badge, price_cents, supplier_cost_cents, description, image_name, supplier_name, supplier_url, active, archived, vault_locked)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 1)
                """,
                (name, category, fitment, batch_tag, badge, price_cents, cost_cents, desc, img_name, sup_name, sup_url),
            )
            flash("Product published and vault-locked.")
            return redirect(url_for("admin"))

        orders = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
        products = conn.execute("SELECT * FROM products ORDER BY archived ASC, id DESC").fetchall()

    order_rows = []
    for o in orders:
        opts = "".join(
            f'<option value="{s}" {"selected" if o["status"]==s else ""}>{s}</option>'
            for s in ("INVOICE_PENDING", "INVOICE_SENT", "PAID_BY_BUYER", "ORDERED_3RD_PARTY", "SHIPPED", "CANCELLED")
        )
        profit_cents = o["total_cents"] - o["cost_cents"]
        margin_pct = (profit_cents / o["total_cents"] * 100) if o["total_cents"] else 0.0
        email_draft, sms_draft, dm_draft = build_invoice_templates(o)
        notes = f"<br><small>Notes: {o['buyer_notes']}</small>" if o["buyer_notes"] else ""
        lock_badge = '<span class="vault-pill">VAULT LOCKED</span>' if o["vault_locked"] else '<span class="batch-pill">UNLOCKED</span>'
        order_rows.append(
            f"""
            <tr>
              <td><strong>#{o['id']}</strong><br><small>{o['created_at']}</small><br>{lock_badge}</td>
              <td style="white-space:pre-line">{o['items_summary']}<br><strong>Total: ${o['total_cents']/100:.2f}</strong><br><small>Cost: ${o['cost_cents']/100:.2f} · Est. Profit: ${profit_cents/100:.2f} ({margin_pct:.1f}%)</small></td>
              <td><strong>{o['customer_name']}</strong><br>{o['customer_email']}<br><small>{o['shipping_address']}</small>{notes}</td>
              <td>
                <form method="post" action="/admin/order/{o['id']}">
                  <input type="url" name="invoice_link" value="{o['invoice_link'] or ''}" class="field" placeholder="Square / PayPal invoice URL">
                  <input type="text" name="supplier_order_ref" value="{o['supplier_order_ref'] or ''}" class="field" placeholder="3rd-party order #">
                  <select name="status" class="field">{opts}</select>
                  <button type="submit" class="btn-dark">Save Invoice &amp; Status</button>
                </form>
                <form method="post" action="/admin/order/{o['id']}/lock" style="margin-top:6px">
                  <button type="submit" class="btn-copy">{'Unlock Order Lock' if o['vault_locked'] else 'Lock Order Forever'}</button>
                </form>
                <div class="tpl-box">
                  <div class="tpl-head"><span>Email Draft</span><button type="button" class="btn-copy" onclick="copyDraft('email-{o['id']}',this)">Copy</button></div>
                  <pre class="draft" id="email-{o['id']}">{email_draft}</pre>
                  <div class="tpl-head"><span>SMS Draft</span><button type="button" class="btn-copy" onclick="copyDraft('sms-{o['id']}',this)">Copy</button></div>
                  <pre class="draft" id="sms-{o['id']}">{sms_draft}</pre>
                  <div class="tpl-head"><span>TikTok / DM Draft</span><button type="button" class="btn-copy" onclick="copyDraft('dm-{o['id']}',this)">Copy</button></div>
                  <pre class="draft" id="dm-{o['id']}">{dm_draft}</pre>
                </div>
              </td>
            </tr>
            """
        )

    prod_rows = []
    for p in products:
        sup = f'<a href="{p["supplier_url"]}" target="_blank">{p["supplier_name"] or "Supplier Link"}</a>' if p["supplier_url"] else "-"
        state = "Archived" if p["archived"] else ("Live" if p["active"] else "Hidden")
        margin = ((p["price_cents"] - p["supplier_cost_cents"]) / p["price_cents"] * 100) if p["price_cents"] else 0.0
        lock_badge = '<span class="vault-pill">VAULT LOCKED</span>' if p["vault_locked"] else '<span class="batch-pill">UNLOCKED</span>'
        prod_rows.append(
            f"""
            <tr>
              <td>{p['name']} <small>({p['category']} · {p['fitment']} · {state})</small><br>{lock_badge}</td>
              <td>${p['price_cents']/100:.2f}<br><small>Cost: ${p['supplier_cost_cents']/100:.2f} ({margin:.1f}%)</small></td>
              <td>{sup}</td>
              <td>
                <div class="actions-row">
                  <form method="post" action="/admin/product/{p['id']}/toggle"><button type="submit" class="btn-dark">{'Hide' if p['active'] else 'Show'}</button></form>
                  <form method="post" action="/admin/product/{p['id']}/archive"><button type="submit" class="btn-dark">{'Unarchive' if p['archived'] else 'Archive'}</button></form>
                  <form method="post" action="/admin/product/{p['id']}/lock"><button type="submit" class="btn-copy">{'Unlock Delete' if p['vault_locked'] else 'Lock Forever'}</button></form>
                  <form method="post" action="/admin/product/{p['id']}/delete" onsubmit="return confirm('Permanently delete this product?');"><button type="submit" class="btn-danger">Delete Permanently</button></form>
                </div>
              </td>
            </tr>
            """
        )

    cat_opts = "".join(f'<option value="{c}">{c}</option>' for c in CATEGORIES if c != "All")
    fit_opts = "".join(f'<option value="{f}">{f}</option>' for f in FITMENTS if f != "All Fitments")
    body = f"""
    <div class="box">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
        <h2 style="margin:0">Seller Central · Add Storm Chasing Product (Vault-Locked)</h2>
        <a href="/admin/orders.csv" class="btn-dark" style="color:#fff">Export Orders CSV</a>
      </div>
      <form method="post" enctype="multipart/form-data" style="margin-top:12px">
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px">
          <div><label>Product Title</label><input type="text" name="name" class="field" required></div>
          <div><label>Category</label><select name="category" class="field">{cat_opts}</select></div>
          <div><label>Vehicle Fitment / Power</label><select name="fitment" class="field">{fit_opts}</select></div>
          <div><label>Batch / Pre-Order Tag</label><input type="text" name="batch_tag" class="field" placeholder="Spring Chase Batch"></div>
          <div><label>Badge</label><input type="text" name="badge" class="field" placeholder="Chaser Pick"></div>
          <div><label>Retail Price (USD)</label><input type="number" step="0.01" name="price" class="field" required></div>
          <div><label>Private Supplier Cost (USD)</label><input type="number" step="0.01" name="supplier_cost" class="field" placeholder="0.00"></div>
          <div><label>Private 3rd-Party Vendor</label><input type="text" name="supplier_name" class="field"></div>
          <div><label>Private Supplier URL</label><input type="url" name="supplier_url" class="field"></div>
        </div>
        <label>Description</label><textarea name="description" rows="2" class="field" required></textarea>
        <label>Image</label><input type="file" name="image" accept=".png,.jpg,.jpeg,.webp" class="field">
        <button type="submit" class="btn-yellow" style="max-width:240px">Publish Listing</button>
      </form>
    </div>
    <div class="box">
      <h2 style="margin-top:0">Manual Invoice Queue (Orders Never Delete Automatically)</h2>
      <table>
        <thead><tr><th>Order</th><th>Items, Cost &amp; Profit</th><th>Customer &amp; Address</th><th>Invoice, Templates &amp; Fulfillment</th></tr></thead>
        <tbody>{"".join(order_rows) or "<tr><td colspan='4'>No invoice requests yet.</td></tr>"}</tbody>
      </table>
    </div>
    <div class="box">
      <h2 style="margin-top:0">Catalog Inventory (Vault-Locked by Default)</h2>
      <table>
        <thead><tr><th>Product</th><th>Price &amp; Margin</th><th>Supplier</th><th>Manual Controls</th></tr></thead>
        <tbody>{"".join(prod_rows) or "<tr><td colspan='4'>No products yet.</td></tr>"}</tbody>
      </table>
    </div>
    """
    return render_page(body)


@app.route("/admin/orders.csv")
@admin_required
def export_orders_csv():
    with db() as conn:
        rows = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id", "created_at", "status", "vault_locked", "total_usd", "cost_usd", "est_profit_usd",
        "customer_name", "customer_email", "shipping_address", "buyer_notes",
        "invoice_link", "supplier_order_ref", "items_summary",
    ])
    for r in rows:
        profit = (r["total_cents"] - r["cost_cents"]) / 100
        writer.writerow([
            r["id"], r["created_at"], r["status"], r["vault_locked"],
            f"{r['total_cents']/100:.2f}", f"{r['cost_cents']/100:.2f}", f"{profit:.2f}",
            r["customer_name"], r["customer_email"], r["shipping_address"],
            r["buyer_notes"], r["invoice_link"], r["supplier_order_ref"], r["items_summary"],
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=vortex-orders.csv"},
    )


@app.route("/admin/order/<int:oid>", methods=["POST"])
@admin_required
def update_order(oid):
    with db() as conn:
        conn.execute(
            "UPDATE orders SET status=?, invoice_link=?, supplier_order_ref=? WHERE id=?",
            (
                request.form["status"],
                request.form.get("invoice_link", "").strip(),
                request.form.get("supplier_order_ref", "").strip(),
                oid,
            ),
        )
    flash(f"Order #{oid} updated.")
    return redirect(url_for("admin"))


@app.route("/admin/order/<int:oid>/lock", methods=["POST"])
@admin_required
def toggle_order_lock(oid):
    with db() as conn:
        conn.execute("UPDATE orders SET vault_locked = 1 - vault_locked WHERE id=?", (oid,))
    flash(f"Order #{oid} vault lock updated.")
    return redirect(url_for("admin"))


@app.route("/admin/product/<int:pid>/toggle", methods=["POST"])
@admin_required
def toggle_product(pid):
    with db() as conn:
        conn.execute("UPDATE products SET active = 1 - active WHERE id=?", (pid,))
    flash("Product visibility updated.")
    return redirect(url_for("admin"))


@app.route("/admin/product/<int:pid>/archive", methods=["POST"])
@admin_required
def archive_product(pid):
    with db() as conn:
        conn.execute("UPDATE products SET archived = 1 - archived WHERE id=?", (pid,))
    flash("Product archive status updated.")
    return redirect(url_for("admin"))


@app.route("/admin/product/<int:pid>/lock", methods=["POST"])
@admin_required
def toggle_product_lock(pid):
    with db() as conn:
        conn.execute("UPDATE products SET vault_locked = 1 - vault_locked WHERE id=?", (pid,))
    flash("Product vault lock updated.")
    return redirect(url_for("admin"))


@app.route("/admin/product/<int:pid>/delete", methods=["POST"])
@admin_required
def delete_product(pid):
    with db() as conn:
        p = conn.execute("SELECT vault_locked FROM products WHERE id=?", (pid,)).fetchone()
        if not p:
            flash("Product not found.")
            return redirect(url_for("admin"))
        if p["vault_locked"]:
            flash("Product is VAULT LOCKED. Click 'Unlock Delete' first, or Archive it instead.")
            return redirect(url_for("admin"))
        used = conn.execute("SELECT COUNT(*) FROM order_items WHERE product_id=?", (pid,)).fetchone()[0]
        if used:
            flash("Cannot permanently delete a product linked to existing orders. Archive it instead.")
            return redirect(url_for("admin"))
        conn.execute("DELETE FROM products WHERE id=?", (pid,))
    flash("Product permanently deleted.")
    return redirect(url_for("admin"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
