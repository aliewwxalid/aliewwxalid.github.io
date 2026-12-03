import re, secrets
from pathlib import Path
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, session, abort, send_from_directory
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
from config import Config
from db import get_db, init_app

load_dotenv()
app = Flask(__name__)
app.config.from_object(Config)
for folder in ("products", "banners"):
    Path(app.config["UPLOAD_FOLDER"], folder).mkdir(parents=True, exist_ok=True)
CSRFProtect(app)
login = LoginManager(app)
login.login_view = "login"
init_app(app)

class User(UserMixin):
    def __init__(self, row):
        self.id, self.name, self.email, self.role = str(row["id"]), row["name"], row["email"], row["role"]

@login.user_loader
def load_user(uid):
    row = get_db().execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    return User(row) if row else None

def roles(*allowed):
    def deco(fn):
        @wraps(fn)
        @login_required
        def wrapped(*a, **kw):
            if current_user.role not in allowed: abort(403)
            return fn(*a, **kw)
        return wrapped
    return deco

def slugify(s):
    return re.sub(r"[^a-zа-яё0-9]+", "-", s.lower()).strip("-") or secrets.token_hex(4)

@app.template_filter("rub")
def rub(value):
    return f"{value:,.0f} ₽".replace(",", " ")

@app.context_processor
def common():
    return {"cart_count": sum(int(x) for x in session.get("cart", {}).values())}

@app.route("/")
def index():
    db=get_db()
    cats=db.execute("SELECT * FROM categories ORDER BY name").fetchall()
    products=db.execute("""SELECT p.*,c.name category_name,(SELECT filename FROM product_images WHERE product_id=p.id LIMIT 1) image
      FROM products p LEFT JOIN categories c ON c.id=p.category_id WHERE p.active=1 ORDER BY p.popular DESC,p.id DESC LIMIT 8""").fetchall()
    return render_template("index.html",categories=cats,products=products)

@app.route("/catalog")
def catalog():
    db=get_db()
    q=request.args.get("q","").strip()
    products=db.execute("""SELECT p.*,c.name category_name,(SELECT filename FROM product_images WHERE product_id=p.id LIMIT 1) image
      FROM products p LEFT JOIN categories c ON c.id=p.category_id WHERE p.active=1 AND (p.name LIKE ? OR p.description LIKE ?)
      ORDER BY p.id DESC""",(f"%{q}%",f"%{q}%")).fetchall()
    return render_template("catalog.html",products=products,q=q)

@app.route("/product/<slug>")
def product(slug):
    db=get_db()
    p=db.execute("SELECT * FROM products WHERE slug=? AND active=1",(slug,)).fetchone()
    if not p: abort(404)
    images=db.execute("SELECT * FROM product_images WHERE product_id=?",(p["id"],)).fetchall()
    reviews=db.execute("""SELECT r.*,u.name FROM reviews r JOIN users u ON u.id=r.user_id
      WHERE r.product_id=? AND r.approved=1 ORDER BY r.id DESC""",(p["id"],)).fetchall()
    return render_template("product.html",p=p,images=images,reviews=reviews)

@app.route("/uploads/<path:name>")
def uploads(name):
    return send_from_directory(app.config["UPLOAD_FOLDER"],name)

@app.route("/register",methods=["GET","POST"])
def register():
    if request.method=="POST":
        name=request.form.get("name","").strip()
        email=request.form.get("email","").strip().lower()
        password=request.form.get("password","")
        if not name or not email or len(password)<8:
            flash("Укажите имя, email и пароль минимум из 8 символов.","error")
        else:
            db=get_db()
            try:
                cur=db.execute("INSERT INTO users(name,email,password_hash) VALUES(?,?,?)",
                    (name,email,generate_password_hash(password)))
                db.commit()
                login_user(User(db.execute("SELECT * FROM users WHERE id=?",(cur.lastrowid,)).fetchone()))
                return redirect(url_for("profile"))
            except Exception:
                db.rollback(); flash("Этот email уже используется.","error")
    return render_template("auth.html",register=True)

@app.route("/login",methods=["GET","POST"])
def login_view():
    if request.method=="POST":
        row=get_db().execute("SELECT * FROM users WHERE email=? AND active=1",(request.form.get("email","").lower(),)).fetchone()
        if row and check_password_hash(row["password_hash"],request.form.get("password","")):
            login_user(User(row))
            return redirect(url_for("admin") if row["role"]!="customer" else url_for("profile"))
        flash("Неверный email или пароль.","error")
    return render_template("auth.html",register=False)

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("index"))

@app.route("/profile")
@login_required
def profile():
    orders=get_db().execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC",(current_user.id,)).fetchall()
    return render_template("profile.html",orders=orders)

@app.route("/cart")
def cart():
    db=get_db(); rows=[]; total=0
    for pid,qty in session.get("cart",{}).items():
        p=db.execute("SELECT * FROM products WHERE id=? AND active=1",(pid,)).fetchone()
        if p:
            line=p["price"]*int(qty); total+=line
            rows.append({"p":p,"qty":int(qty),"line":line})
    return render_template("cart.html",rows=rows,total=total)

@app.route("/cart/add/<int:pid>",methods=["POST"])
def add_cart(pid):
    p=get_db().execute("SELECT id,stock FROM products WHERE id=? AND active=1",(pid,)).fetchone()
    if not p: abort(404)
    cart=session.get("cart",{})
    cart[str(pid)]=min(int(cart.get(str(pid),0))+1,max(1,p["stock"]))
    session["cart"]=cart
    flash("Товар добавлен в корзину.","success")
    return redirect(request.referrer or url_for("cart"))

@app.route("/cart/update",methods=["POST"])
def update_cart():
    cart=session.get("cart",{})
    for pid in list(cart):
        try: qty=int(request.form.get("q_"+pid,0))
        except ValueError: qty=0
        if qty<=0: cart.pop(pid,None)
        else: cart[pid]=min(qty,99)
    session["cart"]=cart
    return redirect(url_for("cart"))

def get_cart_subtotal(db):
    subtotal = 0
    for pid, qty in session.get("cart", {}).items():
        product = db.execute("SELECT price FROM products WHERE id=? AND active=1", (pid,)).fetchone()
        if product:
            subtotal += float(product["price"]) * int(qty)
    return round(subtotal, 2)


@app.get("/promo/check")
def check_promo():
    """Проверка промокода без оформления заказа; сумма берётся из корзины на сервере."""
    db = get_db()
    code = request.args.get("code", "").strip().upper()
    subtotal = get_cart_subtotal(db)
    if not code:
        return {"valid": False, "empty": True, "message": "Введите промокод.", "subtotal": subtotal, "discount": 0, "total": subtotal}
    promo = db.execute("SELECT percent FROM promotions WHERE code=? AND active=1", (code,)).fetchone()
    if not promo:
        return {"valid": False, "message": "Такого активного промокода нет.", "subtotal": subtotal, "discount": 0, "total": subtotal}
    discount = round(subtotal * int(promo["percent"]) / 100, 2)
    return {"valid": True, "percent": int(promo["percent"]), "message": f"Промокод действует — скидка {int(promo['percent'])}%.",
            "subtotal": subtotal, "discount": discount, "total": round(subtotal-discount, 2)}


@app.route("/checkout",methods=["GET","POST"])
def checkout():
    db = get_db()
    subtotal = get_cart_subtotal(db)
    if request.method=="POST":
        cart=session.get("cart",{})
        if not cart: return redirect(url_for("cart"))
        fields=[request.form.get(k,"").strip() for k in ("name","email","phone","address")]
        if not all(fields):
            flash("Заполните контактные данные и адрес.","error")
            return render_template("checkout.html", subtotal=subtotal)
        lines=[]; subtotal=0
        for pid,qty in cart.items():
            p=db.execute("SELECT * FROM products WHERE id=? AND active=1",(pid,)).fetchone()
            if not p or p["stock"]<int(qty):
                flash("Недостаточно товара на складе. Проверьте корзину.","error")
                return redirect(url_for("cart"))
            lines.append((p,int(qty))); subtotal+=p["price"]*int(qty)
        promo_code=request.form.get("promo","").strip().upper()
        promo=db.execute("SELECT * FROM promotions WHERE code=? AND active=1",(promo_code,)).fetchone() if promo_code else None
        if promo_code and not promo:
            flash("Промокод недействителен. Проверьте его или удалите перед оформлением заказа.","error")
            return render_template("checkout.html", subtotal=round(subtotal, 2))
        discount=round(subtotal*promo["percent"]/100,2) if promo else 0
        cur=db.execute("""INSERT INTO orders(user_id,customer_name,email,phone,address,delivery,payment,subtotal,discount,total)
          VALUES(?,?,?,?,?,?,?,?,?,?)""",(current_user.id if current_user.is_authenticated else None,*fields,
          request.form.get("delivery","courier"),request.form.get("payment","on_receipt"),subtotal,discount,subtotal-discount))
        oid=cur.lastrowid
        for p,qty in lines:
            db.execute("INSERT INTO order_items(order_id,product_id,product_name,price,quantity) VALUES(?,?,?,?,?)",(oid,p["id"],p["name"],p["price"],qty))
            db.execute("UPDATE products SET stock=stock-? WHERE id=?",(qty,p["id"]))
        db.commit(); session["cart"]={}
        return render_template("success.html",oid=oid)
    return render_template("checkout.html", subtotal=subtotal)

@app.route("/review/<int:pid>",methods=["POST"])
@login_required
def review(pid):
    try:
        db=get_db()
        db.execute("INSERT INTO reviews(product_id,user_id,rating,body) VALUES(?,?,?,?)",
          (pid,current_user.id,max(1,min(5,int(request.form.get("rating",5)))),request.form.get("body","").strip()))
        db.commit(); flash("Отзыв отправлен на модерацию.","success")
    except Exception: flash("Не удалось добавить отзыв. Возможно, вы уже оставляли отзыв.","error")
    return redirect(request.referrer or url_for("catalog"))

@app.route("/admin")
@roles("owner","manager","content","marketing")
def admin():
    db=get_db()
    stats={"products":db.execute("SELECT COUNT(*) FROM products WHERE active=1").fetchone()[0],
      "orders":db.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
      "customers":db.execute("SELECT COUNT(*) FROM users WHERE role='customer'").fetchone()[0],
      "sales":db.execute("SELECT COALESCE(SUM(total),0) FROM orders").fetchone()[0]}
    return render_template("admin/dashboard.html",stats=stats)

@app.route("/admin/products",methods=["GET","POST"])
@roles("owner","content")
def admin_products():
    db=get_db()
    if request.method=="POST":
        name=request.form.get("name","").strip()
        try: price=float(request.form.get("price",0)); stock=max(0,int(request.form.get("stock",0)))
        except ValueError: flash("Проверьте цену и остаток.","error"); return redirect(url_for("admin_products"))
        if not name or price<0: flash("Введите корректные данные.","error"); return redirect(url_for("admin_products"))
        cur=db.execute("""INSERT INTO products(name,slug,description,price,old_price,stock,popular)
          VALUES(?,?,?,?,?,?,?)""",(name,slugify(name)+"-"+secrets.token_hex(3),request.form.get("description",""),
          price,request.form.get("old_price") or None,stock,1 if request.form.get("popular") else 0))
        pid=cur.lastrowid
        for f in request.files.getlist("photos"):
            if f and f.filename:
                ext=f.filename.rsplit(".",1)[-1].lower()
                if ext in ("jpg","jpeg","png","webp"):
                    fn=secure_filename(f"{pid}_{secrets.token_hex(8)}.{ext}")
                    f.save(Path(app.config["UPLOAD_FOLDER"],"products",fn))
                    db.execute("INSERT INTO product_images(product_id,filename) VALUES(?,?)",(pid,"products/"+fn))
        db.commit(); flash("Товар опубликован.","success")
    products=db.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
    return render_template("admin/products.html",products=products)

@app.route("/admin/orders")
@roles("owner","manager")
def admin_orders():
    orders=get_db().execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    return render_template("admin/orders.html",orders=orders)

@app.route("/admin/order/<int:oid>",methods=["POST"])
@roles("owner","manager")
def order_status(oid):
    status=request.form.get("status")
    if status not in ("new","processing","shipped","completed","cancelled"): abort(400)
    db=get_db(); db.execute("UPDATE orders SET status=? WHERE id=?",(status,oid)); db.commit()
    return redirect(url_for("admin_orders"))

@app.route("/admin/employees",methods=["GET","POST"])
@roles("owner")
def employees():
    db=get_db()
    if request.method=="POST":
        name=request.form.get("name","").strip(); email=request.form.get("email","").lower().strip()
        password=request.form.get("password",""); role=request.form.get("role","manager")
        if role not in ("manager","content","marketing") or len(password)<10 or not name or not email:
            flash("Проверьте поля. Пароль — минимум 10 символов.","error")
        else:
            try:
                db.execute("INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,?)",
                  (name,email,generate_password_hash(password),role)); db.commit(); flash("Сотрудник создан.","success")
            except Exception: db.rollback(); flash("Email уже используется.","error")
    staff=db.execute("SELECT id,name,email,role,active FROM users WHERE role!='customer'").fetchall()
    return render_template("admin/employees.html",staff=staff)

@app.route("/admin/promotions",methods=["GET","POST"])
@roles("owner","marketing")
def promotions():
    db=get_db()
    if request.method=="POST":
        code=request.form.get("code","").upper().strip()
        try: percent=int(request.form.get("percent",0))
        except ValueError: percent=0
        if code and 1<=percent<=90:
            try: db.execute("INSERT INTO promotions(code,percent) VALUES(?,?)",(code,percent)); db.commit(); flash("Промокод создан.","success")
            except Exception: db.rollback(); flash("Такой промокод уже существует.","error")
        else: flash("Скидка должна быть от 1 до 90%.","error")
    promos=db.execute("SELECT * FROM promotions ORDER BY id DESC").fetchall()
    return render_template("admin/promotions.html",promos=promos)

@app.errorhandler(403)
def forbidden(e): return render_template("error.html",code=403,message="Недостаточно прав."),403
@app.errorhandler(404)
def missing(e): return render_template("error.html",code=404,message="Страница не найдена."),404

if __name__=="__main__":
    app.run(debug=True)
