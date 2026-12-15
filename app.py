import hashlib
import json
import secrets
import urllib.request
import urllib.error
import urllib.parse
import urllib.parse
import uuid

from datetime import date
from functools import wraps
from pathlib import Path

import mysql.connector

from flask import (
    Flask,
    render_template,
    redirect,
    url_for,
    flash,
    request,
    jsonify,
    g
)

from flask_login import (
    LoginManager,
    UserMixin,
    login_user,
    login_required,
    logout_user,
    current_user
)

from werkzeug.security import (
    generate_password_hash,
    check_password_hash
)

from werkzeug.utils import secure_filename

from config import Config
from database import get_db, init_db, close_db
from ocr import run_ocr, suggest_fields, calculate_expiry


# ==================================================
# APPLICATION CONFIGURATION
# ==================================================

app = Flask(__name__)
app.config.from_object(Config)

app.teardown_appcontext(close_db)

login_manager = LoginManager(app)
login_manager.login_view = "login"

CATEGORIES = [
    "Fruits",
    "Vegetables",
    "Dairy",
    "Meat & Seafood",
    "Beverages",
    "Snacks",
    "Frozen Food",
    "Groceries",
    "Other"
]

ALLOWED = {"jpg", "jpeg", "png", "webp"}

OFF_IMAGE_HOSTS = {
    "images.openfoodfacts.org",
    "static.openfoodfacts.org",
    "world.openfoodfacts.org"
}

MAX_PRODUCT_IMAGE_SIZE = 5 * 1024 * 1024


# ==================================================
# USER MODEL
# ==================================================

class User(UserMixin):

    def __init__(self, row):
        self.id = str(row["id"])
        self.name = row["name"]
        self.email = row["email"]


@login_manager.user_loader
def load_user(user_id):

    row = get_db().execute(
        "SELECT * FROM users WHERE id = ?",
        (user_id,)
    ).fetchone()

    return User(row) if row else None


# ==================================================
# DATABASE INITIALIZATION
# ==================================================

@app.before_request
def setup_db():

    if not getattr(app, "_initialized", False):
        init_db()
        app._initialized = True


# ==================================================
# GENERAL HELPERS
# ==================================================

def allowed(filename):

    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED
    )


def parse_optional_date(value):

    if not value:
        return None

    if hasattr(value, "isoformat"):
        return value

    return date.fromisoformat(str(value))


def days_until_expiry(value):

    if not value:
        return None

    if hasattr(value, "date"):
        value = value.date()

    if isinstance(value, date):
        expiry = value
    else:
        expiry = date.fromisoformat(str(value)[:10])

    return (expiry - date.today()).days


def expiry_status(value):

    if not value:
        return "Expiry date not recorded"

    days = days_until_expiry(value)

    if days < 0:
        overdue = abs(days)
        return (
            f"Expired {overdue} day(s) ago"
            if overdue != 1
            else "Expired 1 day ago"
        )

    if days == 0:
        return "Expires today"

    if days == 1:
        return "1 day left to expire"

    return f"{days} days left to expire"


def category_from_product(product):

    text = " ".join([
        str(product.get("categories", "")),
        str(product.get("categories_tags", ""))
    ]).lower()

    if any(x in text for x in ["fruit", "apple", "banana"]):
        return "Fruits"

    if any(x in text for x in ["vegetable", "tomato", "potato"]):
        return "Vegetables"

    if any(x in text for x in [
        "dairy", "milk", "cheese", "yogurt", "butter"
    ]):
        return "Dairy"

    if any(x in text for x in [
        "meat", "fish", "seafood", "chicken"
    ]):
        return "Meat & Seafood"

    if any(x in text for x in [
        "beverage", "drink", "juice", "water", "tea", "coffee"
    ]):
        return "Beverages"

    if any(x in text for x in ["snack", "chips", "biscuit"]):
        return "Snacks"

    if "frozen" in text:
        return "Frozen Food"

    if any(x in text for x in [
        "grocery", "rice", "pasta", "flour", "cereal"
    ]):
        return "Groceries"

    return "Other"


def serialize_item(item):

    if not item:
        return None

    result = {}

    for key, value in item.items():

        if value is None:
            result[key] = None

        elif hasattr(value, "isoformat"):
            result[key] = value.isoformat()

        elif key in ("quantity", "mrp"):
            result[key] = float(value)

        else:
            result[key] = value

    return result


def serialize_inventory(inventory):

    if not inventory:
        return None

    result = {}

    for key, value in inventory.items():

        if hasattr(value, "isoformat"):
            result[key] = value.isoformat()
        else:
            result[key] = value

    return result


def api_error(message, status=400):

    return jsonify(
        success=False,
        error=message
    ), status


def calculate_product_expiry(data):

    manufacturing = data.get("manufacturing_date")
    printed = data.get("printed_expiry_date")
    best_value = data.get("best_before_value")
    best_unit = data.get("best_before_unit")

    calculated = None

    if manufacturing and best_value and best_unit and not printed:

        calculated = calculate_expiry(
            date.fromisoformat(str(manufacturing)),
            int(best_value),
            str(best_unit)
        ).isoformat()

    final_expiry = (
        printed
        or calculated
        or data.get("expiry_date")
        or None
    )

    source = (
        "printed" if printed
        else "calculated" if calculated
        else "manual"
    )

    return final_expiry, source


# ==================================================
# PRODUCT IMAGE SEARCH
# OPEN FOOD FACTS
# ==================================================

def is_valid_off_image_url(image_url):

    try:
        parsed = urllib.parse.urlparse(image_url)

        return (
            parsed.scheme == "https"
            and parsed.hostname in OFF_IMAGE_HOSTS
        )

    except (ValueError, TypeError):
        return False


def search_product_images(product_name, brand=""):

    product_name = str(product_name or "").strip()
    brand = str(brand or "").strip()

    if not product_name:
        return []

    search_terms = " ".join(
        value for value in [product_name, brand] if value
    )

    params = {
        "search_terms": search_terms,
        "search_simple": 1,
        "action": "process",
        "json": 1,
        "page_size": 8,
        "fields": (
            "product_name,brands,image_front_url,"
            "image_url,image_front_small_url"
        )
    }

    api_url = (
        "https://world.openfoodfacts.org/cgi/search.pl?"
        + urllib.parse.urlencode(params)
    )

    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "FreshKeep-FoodExpiryTracker/1.0"
        }
    )

    try:

        with urllib.request.urlopen(req, timeout=15) as response:

            final_url = response.geturl()

            if not final_url.startswith(
                "https://world.openfoodfacts.org/"
            ):
                return []

            data = json.loads(
                response.read().decode("utf-8")
            )

        results = []

        for product in data.get("products", []):

            image_url = (
                product.get("image_front_url")
                or product.get("image_url")
                or ""
            )

            if not image_url:
                continue

            if not is_valid_off_image_url(image_url):
                continue

            results.append({
                "product_name": product.get("product_name", ""),
                "brand": product.get("brands", ""),
                "image_url": image_url
            })

        return results

    except (
        urllib.error.URLError,
        urllib.error.HTTPError,
        TimeoutError,
        json.JSONDecodeError
    ):

        app.logger.exception("Product image search failed")

        return []


def download_product_image(image_url):

    if not is_valid_off_image_url(image_url):
        raise ValueError("Invalid product image URL.")

    req = urllib.request.Request(
        image_url,
        headers={
            "User-Agent": "FreshKeep-FoodExpiryTracker/1.0"
        }
    )

    with urllib.request.urlopen(req, timeout=15) as response:

        if not is_valid_off_image_url(response.geturl()):
            raise ValueError("Image redirect is not permitted.")

        content_type = (
            response.headers.get("Content-Type", "")
            .split(";")[0]
            .lower()
        )

        if content_type not in {
            "image/jpeg",
            "image/png",
            "image/webp"
        }:
            raise ValueError("Unsupported image format.")

        image_data = response.read(
            MAX_PRODUCT_IMAGE_SIZE + 1
        )

    if not image_data:
        raise ValueError("Empty image received.")

    if len(image_data) > MAX_PRODUCT_IMAGE_SIZE:
        raise ValueError("Image is too large.")

    extension_map = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp"
    }

    filename = (
        "product_"
        + uuid.uuid4().hex
        + extension_map[content_type]
    )

    upload_folder = Path(
        app.config["UPLOAD_FOLDER"]
    )

    upload_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    with open(upload_folder / filename, "wb") as image_file:
        image_file.write(image_data)

    return filename


# ==================================================
# INVENTORY MANAGEMENT HELPERS
# ==================================================

def get_user_inventories(user_id):

    return get_db().execute(
        """
        SELECT *
        FROM inventories
        WHERE user_id = ?
        ORDER BY created_at ASC, id ASC
        """,
        (user_id,)
    ).fetchall()


def get_or_create_default_inventory(user_id):

    db = get_db()

    inventory = db.execute(
        """
        SELECT *
        FROM inventories
        WHERE user_id = ?
        ORDER BY id ASC
        LIMIT 1
        """,
        (user_id,)
    ).fetchone()

    if inventory:
        return inventory

    cursor = db.execute(
        """
        INSERT INTO inventories (
            user_id,
            inventory_name
        )
        VALUES (?, ?)
        """,
        (user_id, "Inventory 1")
    )

    db.commit()

    return db.execute(
        """
        SELECT *
        FROM inventories
        WHERE id = ?
          AND user_id = ?
        """,
        (cursor.lastrowid, user_id)
    ).fetchone()


def get_selected_inventory(user_id, requested_id=None):

    db = get_db()

    inventories = get_user_inventories(user_id)

    if not inventories:
        return get_or_create_default_inventory(user_id)

    if requested_id:

        try:
            requested_id = int(requested_id)
        except (ValueError, TypeError):
            requested_id = None

        if requested_id:

            selected = db.execute(
                """
                SELECT *
                FROM inventories
                WHERE id = ?
                  AND user_id = ?
                """,
                (requested_id, user_id)
            ).fetchone()

            if selected:
                return selected

    return inventories[0]


def validate_inventory(user_id, inventory_id):

    if inventory_id in (None, ""):
        return get_or_create_default_inventory(user_id)

    try:
        inventory_id = int(inventory_id)
    except (ValueError, TypeError):
        return None

    return get_db().execute(
        """
        SELECT *
        FROM inventories
        WHERE id = ?
          AND user_id = ?
        """,
        (inventory_id, user_id)
    ).fetchone()


def create_inventory(user_id, inventory_name):

    inventory_name = str(inventory_name or "").strip()

    if not inventory_name:
        raise ValueError("Inventory name is required.")

    if len(inventory_name) > 100:
        raise ValueError(
            "Inventory name must be 100 characters or fewer."
        )

    db = get_db()

    existing = db.execute(
        """
        SELECT id
        FROM inventories
        WHERE user_id = ?
          AND LOWER(inventory_name) = LOWER(?)
        """,
        (user_id, inventory_name)
    ).fetchone()

    if existing:
        raise ValueError(
            "An inventory with this name already exists."
        )

    cursor = db.execute(
        """
        INSERT INTO inventories (
            user_id,
            inventory_name
        )
        VALUES (?, ?)
        """,
        (user_id, inventory_name)
    )

    db.commit()

    return db.execute(
        """
        SELECT *
        FROM inventories
        WHERE id = ?
          AND user_id = ?
        """,
        (cursor.lastrowid, user_id)
    ).fetchone()


# ==================================================
# ANDROID TOKEN AUTHENTICATION
# ==================================================

def create_api_token(user_id):

    token = secrets.token_urlsafe(48)

    token_hash = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    get_db().execute(
        """
        INSERT INTO api_tokens (user_id, token_hash)
        VALUES (?, ?)
        """,
        (user_id, token_hash)
    )

    get_db().commit()

    return token


def api_user():
    return g.api_user


def api_token_required(function):

    @wraps(function)
    def wrapper(*args, **kwargs):

        auth_header = request.headers.get(
            "Authorization", ""
        )

        if auth_header.startswith("Bearer "):

            token = auth_header[7:].strip()

            if token:

                token_hash = hashlib.sha256(
                    token.encode("utf-8")
                ).hexdigest()

                row = get_db().execute(
                    """
                    SELECT users.*
                    FROM api_tokens
                    INNER JOIN users
                        ON users.id = api_tokens.user_id
                    WHERE api_tokens.token_hash = ?
                      AND api_tokens.revoked_at IS NULL
                      AND (
                          api_tokens.expires_at IS NULL
                          OR api_tokens.expires_at > CURRENT_TIMESTAMP
                      )
                    """,
                    (token_hash,)
                ).fetchone()

                if row:

                    get_db().execute(
                        """
                        UPDATE api_tokens
                        SET last_used_at = CURRENT_TIMESTAMP
                        WHERE token_hash = ?
                        """,
                        (token_hash,)
                    )

                    get_db().commit()

                    g.api_user = User(row)

                    return function(*args, **kwargs)

        if current_user.is_authenticated:

            g.api_user = current_user

            return function(*args, **kwargs)

        return api_error(
            "Authentication required. Please log in again.",
            401
        )

    return wrapper


# ==================================================
# HOME
# ==================================================

@app.route("/")
def index():

    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    return redirect(url_for("login"))


# ==================================================
# WEBSITE REGISTRATION
# ==================================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    if request.method == "POST":

        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not name or not email or len(password) < 8:

            flash(
                "Enter your name, email and a password of at least 8 characters.",
                "error"
            )

            return render_template(
                "auth.html",
                mode="register"
            )

        db = get_db()

        try:

            password_hash = generate_password_hash(password)

            cursor = db.execute(
                """
                INSERT INTO users (
                    name,
                    email,
                    password_hash
                )
                VALUES (?, ?, ?)
                """,
                (name, email, password_hash)
            )

            db.commit()

            row = db.execute(
                "SELECT * FROM users WHERE id = ?",
                (cursor.lastrowid,)
            ).fetchone()

            get_or_create_default_inventory(row["id"])

            login_user(User(row))

            return redirect(url_for("dashboard"))

        except mysql.connector.IntegrityError:

            db.rollback()

            flash(
                "This email is already registered.",
                "error"
            )

        except mysql.connector.Error:

            db.rollback()

            app.logger.exception(
                "Registration database error"
            )

            flash(
                "Unable to create your account. Please try again.",
                "error"
            )

    return render_template(
        "auth.html",
        mode="register"
    )


# ==================================================
# WEBSITE LOGIN
# ==================================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        try:

            row = get_db().execute(
                "SELECT * FROM users WHERE email = ?",
                (email,)
            ).fetchone()

            if (
                row
                and check_password_hash(
                    row["password_hash"],
                    password
                )
            ):

                get_or_create_default_inventory(row["id"])

                login_user(User(row))

                return redirect(url_for("dashboard"))

            flash(
                "Email or password is incorrect.",
                "error"
            )

        except mysql.connector.Error:

            app.logger.exception("Login database error")

            flash(
                "Unable to connect to the login system.",
                "error"
            )

    return render_template(
        "auth.html",
        mode="login"
    )


# ==================================================
# WEBSITE LOGOUT
# ==================================================

@app.route("/logout")
@login_required
def logout():

    logout_user()

    return redirect(url_for("login"))


# ==================================================
# WEBSITE DASHBOARD
# FOUR-COLUMN INVENTORY DASHBOARD
# ==================================================

@app.route("/dashboard")
@login_required
def dashboard():

    db = get_db()

    inventories = get_user_inventories(current_user.id)

    selected_inventory = get_selected_inventory(
        current_user.id,
        request.args.get("inventory_id")
    )

    inventory_id = selected_inventory["id"]

    items = db.execute(
        """
        SELECT *
        FROM pantry_items
        WHERE user_id = ?
          AND inventory_id = ?
        ORDER BY
            CASE
                WHEN status = 'active' THEN 0
                ELSE 1
            END,
            expiry_date IS NULL,
            expiry_date ASC,
            created_at DESC
        """,
        (current_user.id, inventory_id)
    ).fetchall()

    all_products = []
    near_expiry = []
    expired = []
    consumed_items = []

    for item in items:

        item_status = str(
            item["status"] or "active"
        ).lower()

        if item_status == "consumed":
            consumed_items.append(item)
            continue

        all_products.append(item)

        days = days_until_expiry(item["expiry_date"])

        if days is not None:

            if days < 0:
                expired.append(item)

            elif 0 <= days <= 3:
                near_expiry.append(item)

    active_count = len(all_products)

    return render_template(
        "dashboard.html",

        items=all_products,
        all_products=all_products,
        near_expiry=near_expiry,
        expired=expired,
        consumed_items=consumed_items,

        total=active_count,
        soon=len(near_expiry),
        past=len(expired),
        consumed=len(consumed_items),

        inventories=inventories,
        selected_inventory=selected_inventory,
        inventory_id=inventory_id,

        categories=CATEGORIES,
        expiry_status=expiry_status,
        days_until_expiry=days_until_expiry
    )


# ==================================================
# CREATE NEW WEBSITE INVENTORY
# POST /inventories/create
# ==================================================

@app.route("/inventories/create", methods=["POST"])
@login_required
def create_website_inventory():

    inventory_name = request.form.get(
        "inventory_name", ""
    ).strip()

    try:

        inventory = create_inventory(
            current_user.id,
            inventory_name
        )

        flash(
            f"{inventory['inventory_name']} created successfully.",
            "success"
        )

        return redirect(
            url_for(
                "dashboard",
                inventory_id=inventory["id"]
            )
        )

    except ValueError as error:

        flash(str(error), "error")

    except mysql.connector.Error:

        get_db().rollback()

        app.logger.exception(
            "Inventory creation failed"
        )

        flash(
            "Unable to create inventory.",
            "error"
        )

    return redirect(url_for("dashboard"))


# ==================================================
# DELETE SELECTED WEBSITE INVENTORY
# POST /inventories/delete
# ==================================================

@app.route("/inventories/delete", methods=["POST"])
@login_required
def delete_website_inventory():

    db = get_db()

    inventory_id = request.form.get(
        "inventory_id",
        type=int
    )

    if not inventory_id:

        flash(
            "Please select an inventory to delete.",
            "error"
        )

        return redirect(url_for("dashboard"))

    try:

        inventory = db.execute(
            """
            SELECT *
            FROM inventories
            WHERE id = ?
              AND user_id = ?
            """,
            (inventory_id, current_user.id)
        ).fetchone()

        if not inventory:

            flash(
                "Inventory not found or you do not have permission to delete it.",
                "error"
            )

            return redirect(url_for("dashboard"))

        inventory_count = db.execute(
            """
            SELECT COUNT(*) AS total
            FROM inventories
            WHERE user_id = ?
            """,
            (current_user.id,)
        ).fetchone()["total"]

        if inventory_count <= 1:

            flash(
                "You cannot delete your last remaining inventory. Create another inventory first.",
                "error"
            )

            return redirect(
                url_for(
                    "dashboard",
                    inventory_id=inventory_id
                )
            )

        product_images = db.execute(
            """
            SELECT image_filename
            FROM pantry_items
            WHERE inventory_id = ?
              AND user_id = ?
              AND image_filename IS NOT NULL
            """,
            (inventory_id, current_user.id)
        ).fetchall()

        db.execute(
            """
            DELETE FROM pantry_items
            WHERE inventory_id = ?
              AND user_id = ?
            """,
            (inventory_id, current_user.id)
        )

        db.execute(
            """
            DELETE FROM inventories
            WHERE id = ?
              AND user_id = ?
            """,
            (inventory_id, current_user.id)
        )

        db.commit()

        upload_folder = Path(
            app.config["UPLOAD_FOLDER"]
        )

        for product in product_images:

            filename = product["image_filename"]

            if filename:

                image_path = upload_folder / filename

                try:
                    image_path.unlink(missing_ok=True)

                except OSError:

                    app.logger.warning(
                        "Could not remove product image: %s",
                        filename
                    )

        remaining_inventory = get_selected_inventory(
            current_user.id
        )

        flash(
            f"Inventory '{inventory['inventory_name']}' and its products were permanently deleted.",
            "success"
        )

        return redirect(
            url_for(
                "dashboard",
                inventory_id=remaining_inventory["id"]
            )
        )

    except mysql.connector.Error:

        db.rollback()

        app.logger.exception(
            "Inventory deletion failed"
        )

        flash(
            "Unable to delete this inventory. Your changes have been rolled back.",
            "error"
        )

        return redirect(url_for("dashboard"))


# ==================================================
# WEBSITE ADD PRODUCT
# ==================================================

@app.route("/items/add", methods=["GET", "POST"])
@login_required
def add_item():

    db = get_db()

    inventories = get_user_inventories(current_user.id)

    requested_inventory = (
        request.form.get("inventory_id")
        if request.method == "POST"
        else request.args.get("inventory_id")
    )

    selected_inventory = get_selected_inventory(
        current_user.id,
        requested_inventory
    )

    if request.method == "POST":

        name = request.form.get(
            "product_name", ""
        ).strip()

        if not name:

            flash(
                "Product name is required.",
                "error"
            )

            return render_template(
                "add_item.html",
                categories=CATEGORIES,
                inventories=inventories,
                selected_inventory=selected_inventory,
                product_name="",
                brand="",
                selected_category="Other"
            )

        try:

            quantity = float(
                request.form.get("quantity", "1")
            )

            if quantity <= 0:
                raise ValueError()

        except (ValueError, TypeError):

            flash(
                "Quantity must be greater than zero.",
                "error"
            )

            return render_template(
                "add_item.html",
                categories=CATEGORIES,
                inventories=inventories,
                selected_inventory=selected_inventory,
                product_name=name,
                brand=request.form.get("brand", ""),
                selected_category=request.form.get(
                    "category",
                    "Other"
                )
            )

        category = request.form.get(
            "category",
            "Other"
        )

        if category not in CATEGORIES:
            category = "Other"

        inventory = validate_inventory(
            current_user.id,
            request.form.get("inventory_id")
        )

        if not inventory:

            flash(
                "Please select a valid inventory.",
                "error"
            )

            return redirect(url_for("dashboard"))

        mfg = request.form.get("manufacturing_date") or None
        printed = request.form.get("printed_expiry_date") or None
        bb_value = request.form.get("best_before_value") or None
        bb_unit = request.form.get("best_before_unit") or None

        try:

            parse_optional_date(mfg)
            parse_optional_date(printed)

            parse_optional_date(
                request.form.get("purchase_date") or None
            )

            final_expiry, source = calculate_product_expiry({
                "manufacturing_date": mfg,
                "printed_expiry_date": printed,
                "best_before_value": bb_value,
                "best_before_unit": bb_unit,
                "expiry_date": request.form.get("expiry_date") or None
            })

        except (ValueError, TypeError):

            flash(
                "Please check the supplied dates and best-before value.",
                "error"
            )

            return render_template(
                "add_item.html",
                categories=CATEGORIES,
                inventories=inventories,
                selected_inventory=inventory,
                product_name=name,
                brand=request.form.get("brand", ""),
                selected_category=category
            )

        if bb_value:

            try:

                bb_value = int(bb_value)

                if bb_value <= 0:
                    raise ValueError()

            except (ValueError, TypeError):

                flash(
                    "Best-before value must be positive.",
                    "error"
                )

                return redirect(
                    url_for(
                        "add_item",
                        inventory_id=inventory["id"]
                    )
                )

        image_filename = None

        image = request.files.get("product_image")

        # MANUAL IMAGE HAS PRIORITY.
        if image and image.filename:

            if not allowed(image.filename):

                flash(
                    "Use a JPG, PNG or WEBP image.",
                    "error"
                )

                return redirect(
                    url_for(
                        "add_item",
                        inventory_id=inventory["id"]
                    )
                )

            ext = secure_filename(
                image.filename
            ).rsplit(".", 1)[1].lower()

            image_filename = (
                uuid.uuid4().hex + "." + ext
            )

            upload_folder = Path(
                app.config["UPLOAD_FOLDER"]
            )

            upload_folder.mkdir(
                parents=True,
                exist_ok=True
            )

            image.save(
                upload_folder / image_filename
            )

        else:

            # USE THE USER-CONFIRMED OPEN FOOD FACTS IMAGE.
            selected_image_url = request.form.get(
                "selected_image_url",
                ""
            ).strip()

            if selected_image_url:

                try:

                    image_filename = download_product_image(
                        selected_image_url
                    )

                except (
                    ValueError,
                    urllib.error.URLError,
                    urllib.error.HTTPError,
                    TimeoutError
                ):

                    app.logger.exception(
                        "Selected product image could not be downloaded"
                    )

                    flash(
                        "The selected product image could not be saved. Please select another image or upload one manually.",
                        "error"
                    )

                    return redirect(
                        url_for(
                            "add_item",
                            inventory_id=inventory["id"]
                        )
                    )

        try:

            mrp = request.form.get("mrp") or None

            if mrp is not None:

                mrp = float(mrp)

                if mrp < 0:
                    raise ValueError(
                        "MRP cannot be negative."
                    )

            db.execute(
                """
                INSERT INTO pantry_items
                (
                    user_id,
                    inventory_id,
                    product_name,
                    brand,
                    category,
                    barcode,
                    quantity,
                    quantity_unit,
                    purchase_date,
                    manufacturing_date,
                    printed_expiry_date,
                    best_before_value,
                    best_before_unit,
                    expiry_date,
                    expiry_source,
                    mrp,
                    image_filename,
                    original_ocr_text,
                    verification_status,
                    status
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active'
                )
                """,
                (
                    current_user.id,
                    inventory["id"],
                    name,
                    request.form.get("brand", "").strip(),
                    category,
                    request.form.get("barcode", "").strip() or None,
                    quantity,
                    request.form.get("quantity_unit", "item"),
                    request.form.get("purchase_date") or None,
                    mfg,
                    printed,
                    bb_value,
                    bb_unit,
                    final_expiry,
                    source,
                    mrp,
                    image_filename,
                    request.form.get("ocr_text", ""),
                    "confirmed" if final_expiry else "pending"
                )
            )

            db.commit()

            flash(
                "Product added to your inventory.",
                "success"
            )

            return redirect(
                url_for(
                    "dashboard",
                    inventory_id=inventory["id"]
                )
            )

        except (mysql.connector.Error, ValueError):

            db.rollback()

            app.logger.exception(
                "Product insertion failed"
            )

            if image_filename:

                image_path = (
                    Path(app.config["UPLOAD_FOLDER"])
                    / image_filename
                )

                image_path.unlink(missing_ok=True)

            flash(
                "Unable to save the product. Please try again.",
                "error"
            )

    selected_category = request.args.get(
        "category",
        "Other"
    )

    if selected_category not in CATEGORIES:
        selected_category = "Other"

    return render_template(
        "add_item.html",
        categories=CATEGORIES,
        inventories=inventories,
        selected_inventory=selected_inventory,
        product_name=request.args.get("product_name", ""),
        brand=request.args.get("brand", ""),
        selected_category=selected_category
    )


# ==================================================
# PRODUCT IMAGE SEARCH API
# GET /api/product-image-search?name=...&brand=...
# ==================================================

@app.route("/api/product-image-search", methods=["GET"])
@api_token_required
def product_image_search():

    product_name = request.args.get(
        "name",
        ""
    ).strip()

    brand = request.args.get(
        "brand",
        ""
    ).strip()

    if not product_name:

        return api_error(
            "Enter a product name to search."
        )

    results = search_product_images(
        product_name,
        brand
    )

    return jsonify(
        success=True,
        count=len(results),
        results=results
    )


# ==================================================
# BARCODE PRODUCT LOOKUP
# GET /api/barcode/<barcode>
# ==================================================

@app.route("/api/barcode/<barcode>")
@api_token_required
def barcode_lookup(barcode):

    barcode = barcode.strip()

    if not barcode.isdigit() or not 8 <= len(barcode) <= 14:

        return api_error(
            "Invalid barcode. Please scan again.",
            400
        )

    api_url = (
        "https://world.openfoodfacts.org/api/v2/product/"
        + urllib.parse.quote(barcode)
        + ".json?fields=product_name,brands,categories,"
          "categories_tags,quantity,image_front_url"
    )

    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "FreshKeep-FoodExpiryTracker/1.0"
        }
    )

    try:

        with urllib.request.urlopen(
            req,
            timeout=12
        ) as response:

            data = json.loads(
                response.read().decode("utf-8")
            )

        if data.get("status") != 1:

            return api_error(
                "Product not found. You can enter its details manually.",
                404
            )

        product = data.get("product", {})

        name = (
            product.get("product_name")
            or product.get("product_name_en")
            or ""
        ).strip()

        brand = (
            product.get("brands") or ""
        ).strip()

        if not name:

            return api_error(
                "No product name was found. Please enter it manually.",
                404
            )

        return jsonify(
            success=True,
            barcode=barcode,
            product_name=name,
            brand=brand,
            category=category_from_product(product),
            quantity=product.get("quantity", ""),
            image=product.get("image_front_url", "")
        )

    except urllib.error.HTTPError:

        app.logger.exception(
            "Open Food Facts HTTP error"
        )

        return api_error(
            "Product lookup service is temporarily unavailable.",
            502
        )

    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError
    ):

        app.logger.exception(
            "Barcode lookup failed"
        )

        return api_error(
            "Could not connect to the product database. Try again.",
            502
        )


# ==================================================
# OCR IMAGE SCANNING
# POST /api/scan
# ==================================================

@app.route("/api/scan", methods=["POST"])
@api_token_required
def scan_image():

    image = request.files.get("image")

    if not image or not image.filename:

        return api_error(
            "Choose or capture an image first."
        )

    if not allowed(image.filename):

        return api_error(
            "Use JPG, PNG or WEBP."
        )

    ext = secure_filename(
        image.filename
    ).rsplit(".", 1)[1].lower()

    filename = (
        "scan_" + uuid.uuid4().hex + "." + ext
    )

    folder = Path(
        app.config["UPLOAD_FOLDER"]
    )

    folder.mkdir(
        parents=True,
        exist_ok=True
    )

    path = folder / filename

    image.save(path)

    try:

        text = run_ocr(path)

        return jsonify(
            success=True,
            ocr_text=text,
            fields=suggest_fields(text)
        )

    except Exception:

        app.logger.exception(
            "OCR scanning failed"
        )

        return api_error(
            "Unable to read this image. Please try another image.",
            503
        )

    finally:

        if path.exists():
            path.unlink(missing_ok=True)


# ==================================================
# ANDROID REGISTRATION
# POST /api/auth/register
# ==================================================

@app.route("/api/auth/register", methods=["POST"])
def api_register():

    data = request.get_json(silent=True) or {}

    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))

    if not name or not email or len(password) < 8:

        return api_error(
            "Name, email and a password of at least 8 characters are required."
        )

    db = get_db()

    try:

        password_hash = generate_password_hash(password)

        cursor = db.execute(
            """
            INSERT INTO users (
                name,
                email,
                password_hash
            )
            VALUES (?, ?, ?)
            """,
            (name, email, password_hash)
        )

        db.commit()

        user_id = cursor.lastrowid

        get_or_create_default_inventory(user_id)

        token = create_api_token(user_id)

        return jsonify(
            success=True,
            message="Account created successfully.",
            token=token,
            user={
                "id": user_id,
                "name": name,
                "email": email
            }
        ), 201

    except mysql.connector.IntegrityError:

        db.rollback()

        return api_error(
            "This email is already registered.",
            409
        )

    except mysql.connector.Error:

        db.rollback()

        app.logger.exception(
            "Android registration failed"
        )

        return api_error(
            "Unable to create your account.",
            500
        )


# ==================================================
# ANDROID LOGIN
# POST /api/auth/login
# ==================================================

@app.route("/api/auth/login", methods=["POST"])
def api_login():

    data = request.get_json(silent=True) or {}

    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))

    if not email or not password:

        return api_error(
            "Email and password are required."
        )

    try:

        row = get_db().execute(
            "SELECT * FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if (
            not row
            or not check_password_hash(
                row["password_hash"],
                password
            )
        ):

            return api_error(
                "Email or password is incorrect.",
                401
            )

        get_or_create_default_inventory(row["id"])

        token = create_api_token(row["id"])

        return jsonify(
            success=True,
            message="Login successful.",
            token=token,
            user={
                "id": row["id"],
                "name": row["name"],
                "email": row["email"]
            }
        )

    except mysql.connector.Error:

        get_db().rollback()

        app.logger.exception(
            "Android login failed"
        )

        return api_error(
            "Unable to connect to the login system.",
            500
        )


# ==================================================
# ANDROID LOGOUT
# POST /api/auth/logout
# ==================================================

@app.route("/api/auth/logout", methods=["POST"])
@api_token_required
def api_logout():

    auth_header = request.headers.get(
        "Authorization",
        ""
    )

    token = (
        auth_header[7:].strip()
        if auth_header.startswith("Bearer ")
        else ""
    )

    if token:

        token_hash = hashlib.sha256(
            token.encode("utf-8")
        ).hexdigest()

        get_db().execute(
            """
            UPDATE api_tokens
            SET revoked_at = CURRENT_TIMESTAMP
            WHERE token_hash = ?
            """,
            (token_hash,)
        )

        get_db().commit()

    return jsonify(
        success=True,
        message="Logged out successfully."
    )


# ==================================================
# ANDROID CURRENT USER
# GET /api/auth/me
# ==================================================

@app.route("/api/auth/me", methods=["GET"])
@api_token_required
def api_me():

    user = api_user()

    return jsonify(
        success=True,
        user={
            "id": user.id,
            "name": user.name,
            "email": user.email
        }
    )


# ==================================================
# ANDROID INVENTORIES
# GET  /api/inventories
# POST /api/inventories
# ==================================================

@app.route("/api/inventories", methods=["GET", "POST"])
@api_token_required
def api_inventories():

    user = api_user()
    db = get_db()

    if request.method == "GET":

        inventories = get_user_inventories(user.id)

        return jsonify(
            success=True,
            count=len(inventories),
            inventories=[
                serialize_inventory(item)
                for item in inventories
            ]
        )

    data = request.get_json(silent=True) or {}

    inventory_name = str(
        data.get("inventory_name", "")
    ).strip()

    try:

        inventory = create_inventory(
            user.id,
            inventory_name
        )

        return jsonify(
            success=True,
            message="Inventory created successfully.",
            inventory=serialize_inventory(inventory)
        ), 201

    except ValueError as error:

        return api_error(
            str(error),
            400
        )

    except mysql.connector.Error:

        db.rollback()

        app.logger.exception(
            "Android inventory creation failed"
        )

        return api_error(
            "Unable to create inventory.",
            500
        )


# ==================================================
# ANDROID DASHBOARD STATISTICS
# GET /api/dashboard
# ==================================================

@app.route("/api/dashboard", methods=["GET"])
@api_token_required
def api_dashboard():

    user = api_user()
    db = get_db()

    selected_inventory = get_selected_inventory(
        user.id,
        request.args.get("inventory_id")
    )

    inventory_id = selected_inventory["id"]

    items = db.execute(
        """
        SELECT expiry_date, status
        FROM pantry_items
        WHERE user_id = ?
          AND inventory_id = ?
        """,
        (user.id, inventory_id)
    ).fetchall()

    active_items = [
        item for item in items
        if str(item["status"] or "active").lower() == "active"
    ]

    soon = 0
    past = 0

    for item in active_items:

        days = days_until_expiry(item["expiry_date"])

        if days is not None:

            if 0 <= days <= 3:
                soon += 1

            elif days < 0:
                past += 1

    consumed = sum(
        1 for item in items
        if str(item["status"] or "").lower() == "consumed"
    )

    return jsonify(
        success=True,
        inventory=serialize_inventory(selected_inventory),
        statistics={
            "total": len(active_items),
            "expiring_soon": soon,
            "expired": past,
            "consumed": consumed
        }
    )


# ==================================================
# ANDROID INVENTORY ITEMS
# GET  /api/items
# POST /api/items
# ==================================================

@app.route("/api/items", methods=["GET", "POST"])
@api_token_required
def api_items():

    user = api_user()
    db = get_db()

    if request.method == "GET":

        selected_inventory = get_selected_inventory(
            user.id,
            request.args.get("inventory_id")
        )

        items = db.execute(
            """
            SELECT *
            FROM pantry_items
            WHERE user_id = ?
              AND inventory_id = ?
            ORDER BY
                CASE WHEN status = 'active' THEN 0 ELSE 1 END,
                expiry_date IS NULL,
                expiry_date ASC,
                created_at DESC
            """,
            (user.id, selected_inventory["id"])
        ).fetchall()

        return jsonify(
            success=True,
            inventory=serialize_inventory(selected_inventory),
            count=len(items),
            items=[
                serialize_item(item)
                for item in items
            ]
        )

    data = request.get_json(silent=True) or {}

    name = str(
        data.get("product_name", "")
    ).strip()

    if not name:
        return api_error("Product name is required.")

    try:

        quantity = float(
            data.get("quantity", 1)
        )

        if quantity <= 0:
            return api_error(
                "Quantity must be greater than zero."
            )

        category = data.get(
            "category",
            "Other"
        )

        if category not in CATEGORIES:
            category = "Other"

        inventory = validate_inventory(
            user.id,
            data.get("inventory_id")
        )

        if not inventory:
            return api_error(
                "Selected inventory was not found.",
                404
            )

        manufacturing = data.get("manufacturing_date") or None
        printed = data.get("printed_expiry_date") or None
        best_value = data.get("best_before_value") or None
        best_unit = data.get("best_before_unit") or None
        purchase_date = data.get("purchase_date") or None

        if best_value is not None:

            best_value = int(best_value)

            if best_value <= 0:
                return api_error(
                    "Best-before value must be positive."
                )

        for value in (
            manufacturing,
            printed,
            purchase_date,
            data.get("expiry_date")
        ):
            parse_optional_date(value)

        expiry_data = {
            "manufacturing_date": manufacturing,
            "printed_expiry_date": printed,
            "best_before_value": best_value,
            "best_before_unit": best_unit,
            "expiry_date": data.get("expiry_date")
        }

        final_expiry, source = calculate_product_expiry(
            expiry_data
        )

        mrp = data.get("mrp")

        if mrp not in (None, ""):

            mrp = float(mrp)

            if mrp < 0:
                return api_error(
                    "MRP cannot be negative."
                )

        else:
            mrp = None

        cursor = db.execute(
            """
            INSERT INTO pantry_items
            (
                user_id,
                inventory_id,
                product_name,
                brand,
                category,
                barcode,
                quantity,
                quantity_unit,
                purchase_date,
                manufacturing_date,
                printed_expiry_date,
                best_before_value,
                best_before_unit,
                expiry_date,
                expiry_source,
                mrp,
                verification_status,
                status
            )
            VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, 'active'
            )
            """,
            (
                user.id,
                inventory["id"],
                name,
                str(data.get("brand", "")).strip() or None,
                category,
                str(data.get("barcode", "")).strip() or None,
                quantity,
                str(data.get("quantity_unit", "item")),
                purchase_date,
                manufacturing,
                printed,
                best_value,
                best_unit,
                final_expiry,
                source,
                mrp,
                "confirmed" if final_expiry else "pending"
            )
        )

        db.commit()

        item = db.execute(
            """
            SELECT *
            FROM pantry_items
            WHERE id = ?
              AND user_id = ?
            """,
            (cursor.lastrowid, user.id)
        ).fetchone()

        return jsonify(
            success=True,
            message="Product added successfully.",
            item=serialize_item(item)
        ), 201

    except (ValueError, TypeError):

        db.rollback()

        return api_error(
            "Please check the supplied dates and numbers."
        )

    except mysql.connector.Error:

        db.rollback()

        app.logger.exception(
            "Android product insertion failed"
        )

        return api_error(
            "Unable to save the product.",
            500
        )


# ==================================================
# ANDROID SINGLE PRODUCT
# GET / PUT / PATCH / DELETE
# /api/items/<item_id>
# ==================================================

@app.route(
    "/api/items/<int:item_id>",
    methods=["GET", "PUT", "PATCH", "DELETE"]
)
@api_token_required
def api_item_detail(item_id):

    user = api_user()
    db = get_db()

    item = db.execute(
        """
        SELECT *
        FROM pantry_items
        WHERE id = ?
          AND user_id = ?
        """,
        (item_id, user.id)
    ).fetchone()

    if not item:
        return api_error(
            "Product not found.",
            404
        )

    if request.method == "GET":

        return jsonify(
            success=True,
            item=serialize_item(item)
        )

    if request.method == "DELETE":

        db.execute(
            """
            DELETE FROM pantry_items
            WHERE id = ?
              AND user_id = ?
            """,
            (item_id, user.id)
        )

        db.commit()

        return jsonify(
            success=True,
            message="Product deleted successfully."
        )

    data = request.get_json(silent=True) or {}

    try:

        name = str(
            data.get(
                "product_name",
                item["product_name"]
            )
        ).strip()

        if not name:
            return api_error(
                "Product name is required."
            )

        quantity = float(
            data.get(
                "quantity",
                item["quantity"]
            )
        )

        if quantity <= 0:
            return api_error(
                "Quantity must be greater than zero."
            )

        category = data.get(
            "category",
            item["category"]
        )

        if category not in CATEGORIES:
            category = "Other"

        manufacturing = data.get(
            "manufacturing_date",
            item["manufacturing_date"]
        )

        printed = data.get(
            "printed_expiry_date",
            item["printed_expiry_date"]
        )

        best_value = data.get(
            "best_before_value",
            item["best_before_value"]
        )

        best_unit = data.get(
            "best_before_unit",
            item["best_before_unit"]
        )

        if best_value not in (None, ""):

            best_value = int(best_value)

            if best_value <= 0:
                return api_error(
                    "Best-before value must be positive."
                )

        else:
            best_value = None

        purchase_date = data.get(
            "purchase_date",
            item["purchase_date"]
        )

        expiry_data = {
            "manufacturing_date": manufacturing,
            "printed_expiry_date": printed,
            "best_before_value": best_value,
            "best_before_unit": best_unit,
            "expiry_date": data.get(
                "expiry_date",
                item["expiry_date"]
            )
        }

        for value in (
            manufacturing,
            printed,
            purchase_date,
            expiry_data["expiry_date"]
        ):
            parse_optional_date(value)

        final_expiry, source = calculate_product_expiry(
            expiry_data
        )

        mrp = data.get(
            "mrp",
            item["mrp"]
        )

        if mrp not in (None, ""):

            mrp = float(mrp)

            if mrp < 0:
                return api_error(
                    "MRP cannot be negative."
                )

        else:
            mrp = None

        inventory_id = data.get(
            "inventory_id",
            item["inventory_id"]
        )

        inventory = validate_inventory(
            user.id,
            inventory_id
        )

        if not inventory:
            return api_error(
                "Selected inventory was not found.",
                404
            )

        db.execute(
            """
            UPDATE pantry_items
            SET inventory_id = ?,
                product_name = ?,
                brand = ?,
                category = ?,
                barcode = ?,
                quantity = ?,
                quantity_unit = ?,
                purchase_date = ?,
                manufacturing_date = ?,
                printed_expiry_date = ?,
                best_before_value = ?,
                best_before_unit = ?,
                expiry_date = ?,
                expiry_source = ?,
                mrp = ?
            WHERE id = ?
              AND user_id = ?
            """,
            (
                inventory["id"],
                name,
                data.get("brand", item["brand"]),
                category,
                data.get("barcode", item["barcode"]),
                quantity,
                data.get(
                    "quantity_unit",
                    item["quantity_unit"]
                ),
                purchase_date,
                manufacturing,
                printed,
                best_value,
                best_unit,
                final_expiry,
                source,
                mrp,
                item_id,
                user.id
            )
        )

        db.commit()

        updated = db.execute(
            """
            SELECT *
            FROM pantry_items
            WHERE id = ?
              AND user_id = ?
            """,
            (item_id, user.id)
        ).fetchone()

        return jsonify(
            success=True,
            message="Product updated successfully.",
            item=serialize_item(updated)
        )

    except (ValueError, TypeError):

        db.rollback()

        return api_error(
            "Please check the supplied dates and numbers."
        )

    except mysql.connector.Error:

        db.rollback()

        app.logger.exception(
            "Android product update failed"
        )

        return api_error(
            "Unable to update the product.",
            500
        )


# ==================================================
# ANDROID MARK PRODUCT AS CONSUMED
# POST /api/items/<item_id>/consume
# ==================================================

@app.route(
    "/api/items/<int:item_id>/consume",
    methods=["POST"]
)
@api_token_required
def api_consume_item(item_id):

    user = api_user()

    cursor = get_db().execute(
        """
        UPDATE pantry_items
        SET status = 'consumed',
            consumed_at = CURRENT_TIMESTAMP
        WHERE id = ?
          AND user_id = ?
          AND status = 'active'
        """,
        (item_id, user.id)
    )

    get_db().commit()

    if cursor.rowcount == 0:

        return api_error(
            "Active product not found.",
            404
        )

    return jsonify(
        success=True,
        message="Product marked as consumed."
    )


# ==================================================
# WEBSITE MARK PRODUCT AS CONSUMED
# ==================================================

@app.route(
    "/items/<int:item_id>/consume",
    methods=["POST"]
)
@login_required
def consume(item_id):

    db = get_db()

    inventory_id = request.form.get("inventory_id")

    cursor = db.execute(
        """
        UPDATE pantry_items
        SET status = 'consumed',
            consumed_at = CURRENT_TIMESTAMP
        WHERE id = ?
          AND user_id = ?
          AND status = 'active'
        """,
        (item_id, current_user.id)
    )

    db.commit()

    if cursor.rowcount:

        flash(
            "Product marked as consumed.",
            "success"
        )

    else:

        flash(
            "Product could not be marked as consumed.",
            "error"
        )

    return redirect(
        url_for(
            "dashboard",
            inventory_id=inventory_id
        )
    )


# ==================================================
# WEBSITE DELETE PRODUCT
# ==================================================

@app.route(
    "/items/<int:item_id>/delete",
    methods=["POST"]
)
@login_required
def delete(item_id):

    if request.form.get("confirm_delete") != "1":

        flash(
            "Please confirm before permanently deleting a product.",
            "error"
        )

        return redirect(
            url_for(
                "dashboard",
                inventory_id=request.form.get("inventory_id")
            )
        )

    db = get_db()

    inventory_id = request.form.get("inventory_id")

    item = db.execute(
        """
        SELECT image_filename
        FROM pantry_items
        WHERE id = ?
          AND user_id = ?
        """,
        (item_id, current_user.id)
    ).fetchone()

    if not item:

        flash(
            "Product not found.",
            "error"
        )

        return redirect(
            url_for(
                "dashboard",
                inventory_id=inventory_id
            )
        )

    db.execute(
        """
        DELETE FROM pantry_items
        WHERE id = ?
          AND user_id = ?
        """,
        (item_id, current_user.id)
    )

    db.commit()

    if item["image_filename"]:

        image_path = (
            Path(app.config["UPLOAD_FOLDER"])
            / item["image_filename"]
        )

        image_path.unlink(missing_ok=True)

    flash(
        "Product permanently deleted.",
        "success"
    )

    return redirect(
        url_for(
            "dashboard",
            inventory_id=inventory_id
        )
    )


# ==================================================
# APPLICATION START
# ==================================================

if __name__ == "__main__":

    Path(
        app.config["UPLOAD_FOLDER"]
    ).mkdir(
        parents=True,
        exist_ok=True
    )

    app.run(
        host="0.0.0.0",
        port=5000,
        debug=True
    )