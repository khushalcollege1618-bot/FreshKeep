
import os
import mysql.connector

from flask import current_app, g


# ==================================================
# DATABASE SCHEMA
# ==================================================

SCHEMA = [

    # ------------------------------------------------
    # USERS TABLE
    # ------------------------------------------------

    """
    CREATE TABLE IF NOT EXISTS users (
        id INT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(150) NOT NULL,
        email VARCHAR(255) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB
    """,

    # ------------------------------------------------
    # INVENTORIES TABLE
    # ------------------------------------------------

    """
    CREATE TABLE IF NOT EXISTS inventories (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        inventory_name VARCHAR(100) NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

        UNIQUE KEY unique_user_inventory (user_id, inventory_name),
        INDEX idx_inventory_user (user_id),

        CONSTRAINT fk_inventory_user
            FOREIGN KEY (user_id)
            REFERENCES users(id)
            ON DELETE CASCADE
    ) ENGINE=InnoDB
    """,

    # ------------------------------------------------
    # PANTRY ITEMS TABLE
    # ------------------------------------------------

    """
    CREATE TABLE IF NOT EXISTS pantry_items (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        inventory_id INT NULL,

        product_name VARCHAR(255) NOT NULL,
        brand VARCHAR(255),
        category VARCHAR(100) NOT NULL DEFAULT 'Other',
        barcode VARCHAR(64) NULL,

        quantity DECIMAL(10,2) NOT NULL DEFAULT 1,
        quantity_unit VARCHAR(50) NOT NULL DEFAULT 'item',

        purchase_date DATE,
        manufacturing_date DATE,
        printed_expiry_date DATE,

        best_before_value INT,
        best_before_unit VARCHAR(50),

        expiry_date DATE,
        expiry_source VARCHAR(50) NOT NULL DEFAULT 'manual',
        mrp DECIMAL(10,2) NULL,

        image_filename VARCHAR(255),
        original_ocr_text LONGTEXT,

        verification_status VARCHAR(50) NOT NULL DEFAULT 'pending',
        status VARCHAR(50) NOT NULL DEFAULT 'active',

        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        consumed_at DATETIME NULL,

        INDEX idx_pantry_user (user_id),
        INDEX idx_pantry_expiry (expiry_date),
        INDEX idx_pantry_inventory (inventory_id),

        CONSTRAINT fk_pantry_user
            FOREIGN KEY (user_id)
            REFERENCES users(id)
            ON DELETE CASCADE,

        CONSTRAINT fk_pantry_inventory
            FOREIGN KEY (inventory_id)
            REFERENCES inventories(id)
            ON DELETE SET NULL
    ) ENGINE=InnoDB
    """,

    # ------------------------------------------------
    # NOTIFICATION LOGS TABLE (NEW)
    # ------------------------------------------------

    """
    CREATE TABLE IF NOT EXISTS notification_logs (
        id INT AUTO_INCREMENT PRIMARY KEY,

        user_id INT NOT NULL,
        pantry_item_id INT NOT NULL,

        reminder_stage VARCHAR(30) NOT NULL,
        expiry_date DATE NOT NULL,

        sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

        UNIQUE KEY unique_item_reminder (
            pantry_item_id,
            reminder_stage,
            expiry_date
        ),

        INDEX idx_notification_user (user_id),
        INDEX idx_notification_item (pantry_item_id),

        CONSTRAINT fk_notification_user
            FOREIGN KEY (user_id)
            REFERENCES users(id)
            ON DELETE CASCADE,

        CONSTRAINT fk_notification_pantry_item
            FOREIGN KEY (pantry_item_id)
            REFERENCES pantry_items(id)
            ON DELETE CASCADE

    ) ENGINE=InnoDB
    """,

    # ------------------------------------------------
    # API TOKENS TABLE
    # ------------------------------------------------

    """
    CREATE TABLE IF NOT EXISTS api_tokens (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        token_hash CHAR(64) NOT NULL UNIQUE,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        last_used_at DATETIME NULL,
        expires_at DATETIME NULL,
        revoked_at DATETIME NULL,

        INDEX idx_api_tokens_user (user_id),

        CONSTRAINT fk_api_token_user
            FOREIGN KEY (user_id)
            REFERENCES users(id)
            ON DELETE CASCADE
    ) ENGINE=InnoDB
    """
]


# ==================================================
# DATABASE CONNECTION WRAPPER
# ==================================================

class DatabaseConnection:

    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, params=None):

        cursor = self.connection.cursor(dictionary=True)

        query = query.replace("?", "%s")

        cursor.execute(query, params or ())

        return cursor

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def close(self):
        self.connection.close()


# ==================================================
# GET DATABASE CONNECTION
# ==================================================

def get_db():

    if "db" not in g:

        # ------------------------------------------
        # TiDB Cloud CA Certificate
        # ------------------------------------------

        ca_certificate = os.path.join(
            current_app.root_path,
            "certs",
            "isrgrootx1.pem"
        )

        if not os.path.isfile(ca_certificate):

            raise FileNotFoundError(
                f"TiDB Cloud CA certificate not found: "
                f"{ca_certificate}"
            )

        # ------------------------------------------
        # TiDB Cloud Database Connection
        # ------------------------------------------

        connection = mysql.connector.connect(

            host=current_app.config["MYSQL_HOST"],

            port=int(
                current_app.config.get("MYSQL_PORT", 4000)
            ),

            user=current_app.config["MYSQL_USER"],

            password=current_app.config["MYSQL_PASSWORD"],

            database=current_app.config["MYSQL_DATABASE"],

            # SSL certificate verification
            ssl_ca=ca_certificate,
            ssl_verify_cert=True,
            ssl_verify_identity=True,

            # Connection settings
            connection_timeout=15,
            autocommit=False
        )

        g.db = DatabaseConnection(connection)

    return g.db


# ==================================================
# SCHEMA MIGRATION HELPERS
# ==================================================

def column_exists(db, table_name, column_name):

    row = db.execute(
        """
        SELECT COUNT(*) AS total
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = ?
          AND COLUMN_NAME = ?
        """,
        (table_name, column_name)
    ).fetchone()

    return row["total"] > 0


def add_column_if_missing(
    db,
    table_name,
    column_name,
    definition
):

    if not column_exists(db, table_name, column_name):

        db.execute(
            f"ALTER TABLE `{table_name}` "
            f"ADD `{column_name}` {definition}"
        )

        current_app.logger.info(
            "Added database column: %s.%s",
            table_name,
            column_name
        )


# ==================================================
# MIGRATE EXISTING DATABASE
# ==================================================

def migrate_database(db):

    # Add missing columns without deleting records.

    add_column_if_missing(
        db,
        "pantry_items",
        "mrp",
        "DECIMAL(10,2) NULL"
    )

    add_column_if_missing(
        db,
        "pantry_items",
        "barcode",
        "VARCHAR(64) NULL"
    )

    add_column_if_missing(
        db,
        "pantry_items",
        "inventory_id",
        "INT NULL"
    )

    # ----------------------------------------------
    # Create Default Inventory For Existing Users
    # ----------------------------------------------

    users = db.execute(
        "SELECT id FROM users"
    ).fetchall()

    for user in users:

        user_id = user["id"]

        db.execute(
            """
            INSERT INTO inventories (
                user_id,
                inventory_name
            )
            VALUES (?, 'Inventory 1')

            ON DUPLICATE KEY UPDATE
                inventory_name = VALUES(inventory_name)
            """,
            (user_id,)
        )

        inventory = db.execute(
            """
            SELECT id
            FROM inventories
            WHERE user_id = ?
              AND inventory_name = 'Inventory 1'
            """,
            (user_id,)
        ).fetchone()

        if inventory:

            db.execute(
                """
                UPDATE pantry_items
                SET inventory_id = ?
                WHERE user_id = ?
                  AND inventory_id IS NULL
                """,
                (inventory["id"], user_id)
            )

    current_app.logger.info(
        "Database migrations completed successfully."
    )


# ==================================================
# INITIALIZE DATABASE
# ==================================================

def init_db():

    db = get_db()

    try:

        # Create tables in dependency order.

        for statement in SCHEMA:
            db.execute(statement)

        # Migrate existing database.

        migrate_database(db)

        db.commit()

        current_app.logger.info(
            "FreshKeep TiDB Cloud database "
            "initialized successfully."
        )

    except Exception:

        db.rollback()

        current_app.logger.exception(
            "Failed to initialize FreshKeep database."
        )

        raise


# ==================================================
# CLOSE DATABASE CONNECTION
# ==================================================

def close_db(error=None):

    db = g.pop("db", None)

    if db is not None:
        db.close()
