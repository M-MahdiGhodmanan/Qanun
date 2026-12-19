"""Business rules shared by the central server and its tests."""

from __future__ import annotations

import base64
from datetime import date, datetime, timedelta

from database import days_until, hash_password, now_text, seed_demo, today, verify_password


STAFF_ROLES = ("manager", "pharmacist", "warehouseKeeper")
CATEGORIES = ("OTC", "prescription", "controlled")


class QanunError(ValueError):
    pass


class PermissionDenied(QanunError):
    pass


class StockShortage(QanunError):
    def __init__(self, message, alternatives=()):
        super().__init__(message)
        self.alternatives = list(alternatives)


def whole(value, label, minimum=0):
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise QanunError(f"{label} باید عدد صحیح و حداقل {minimum} باشد.")
    return value


def text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise QanunError(f"{label} را وارد کنید.")
    return value.strip()


def public_user(row):
    return {"user_id": row["user_id"], "role": row["role"], "full_name": row["full_name"],
            "username": row["username"], "national_id": row["national_id"]}


def audit(conn, actor, operation, description, receipt_id=None, drug_id=None, delta=None, when=None):
    if delta is not None and receipt_id is None:
        raise QanunError("تغییر موجودی باید به یک سری متصل باشد.")
    conn.execute(
        """INSERT INTO audit_events(actor_id,receipt_id,drug_id,occurred_at,operation_type,
           description,quantity_delta) VALUES (?,?,?,?,?,?,?)""",
        (actor["user_id"], receipt_id, drug_id, when or now_text(), operation, description, delta))


class Service:
    def __init__(self, db):
        self.db = db

    def _require(self, actor, *roles, allow_manager=True, allow_patient=False):
        if not actor or not actor.get("user_id"):
            raise PermissionDenied("ابتدا وارد سامانه شوید.")
        if actor["role"] == "patient" and not allow_patient:
            raise PermissionDenied("این بخش برای بیماران در دسترس نیست.")
        if allow_manager and actor["role"] == "manager":
            return actor
        if roles and actor["role"] not in roles:
            raise PermissionDenied("شما به این عملیات دسترسی ندارید.")
        return actor

    # ---- authentication and users -------------------------------------------------

    def auth_login(self, username, password):
        username = text(username, "نام کاربری")
        if not isinstance(password, str):
            raise QanunError("رمز عبور را وارد کنید.")
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username=? AND role<>'patient'", (username,)).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            raise QanunError("نام کاربری یا رمز عبور نادرست است.")
        actor = {"user_id": row["user_id"], "role": row["role"]}
        with self.db.transaction() as conn:
            audit(conn, actor, "login", "ورود به سامانه")
        return public_user(row)

    def auth_patient(self, national_id):
        national_id = text(national_id, "کد ملی")
        if len(national_id) != 10 or not national_id.isdigit():
            raise QanunError("کد ملی باید ده رقم باشد.")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE role='patient' AND national_id=?", (national_id,)).fetchone()
            if row is None:
                conn.execute("INSERT INTO users(role,national_id) VALUES ('patient',?)", (national_id,))
                row = conn.execute(
                    "SELECT * FROM users WHERE role='patient' AND national_id=?", (national_id,)).fetchone()
            audit(conn, public_user(row), "patient_login", "ورود بیمار با کد ملی")
        return public_user(row)

    def auth_logout(self, actor):
        self._require(actor, allow_patient=True)
        with self.db.transaction() as conn:
            audit(conn, actor, "logout", "خروج از سامانه")

    def users_list(self, actor):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("فهرست حساب‌ها فقط برای مدیر است.")
        with self.db.read() as conn:
            return [dict(row) for row in conn.execute(
                """SELECT user_id, role, full_name, username FROM users
                   WHERE role<>'patient' ORDER BY role, username""")]

    def users_create(self, actor, username, password, full_name, role):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ایجاد حساب فقط برای مدیر است.")
        username = text(username, "نام کاربری")
        full_name = text(full_name, "نام و نام خانوادگی")
        if role not in STAFF_ROLES:
            raise QanunError("نقش کاربر معتبر نیست.")
        digest = hash_password(password)
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                raise QanunError("این نام کاربری قبلاً ثبت شده است.")
            cursor = conn.execute(
                "INSERT INTO users(role,full_name,username,password_hash) VALUES (?,?,?,?)",
                (role, full_name, username, digest))
            audit(conn, actor, "user_create", f"ایجاد حساب {username} با نقش {role}")
            return cursor.lastrowid

    def users_update(self, actor, user_id, full_name, role=None, password=None):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ویرایش حساب فقط برای مدیر است.")
        user_id = whole(user_id, "شناسه کاربر", 1)
        full_name = text(full_name, "نام و نام خانوادگی")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            if row is None or row["role"] == "patient":
                raise QanunError("حساب کارمند پیدا نشد.")
            role = role or row["role"]
            if role not in STAFF_ROLES:
                raise QanunError("نقش کاربر معتبر نیست.")
            conn.execute("UPDATE users SET full_name=?, role=? WHERE user_id=?",
                         (full_name, role, user_id))
            if password:
                conn.execute("UPDATE users SET password_hash=? WHERE user_id=?",
                             (hash_password(password), user_id))
            audit(conn, actor, "user_update", f"ویرایش حساب {row['username']}")

    # ---- catalogue ----------------------------------------------------------------

    def drugs_list(self, actor, query=""):
        self._require(actor)
        query = (query or "").strip()
        pattern = f"%{query}%"
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT d.*, p.conditions,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.drug_id=d.drug_id AND b.status='active' AND bal.physical_qty>0),0) AS stock,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.drug_id=d.drug_id AND b.status='active' AND bal.physical_qty>0
                         AND b.expiry_date>=?),0) AS sellable_stock
                   FROM drugs d JOIN storage_profiles p ON p.profile_id=d.storage_profile_id
                   WHERE ?='' OR d.brand_name LIKE ? OR d.generic_name LIKE ?
                         OR d.drug_code LIKE ? OR d.barcode LIKE ?
                   ORDER BY d.is_active DESC, d.brand_name""",
                (today(), query, pattern, pattern, pattern, pattern))
            result = []
            for row in rows:
                item = dict(row)
                item["active"] = bool(row["is_active"])
                item["is_low_stock"] = row["sellable_stock"] < row["min_stock"]
                item["requires_prescription"] = row["category"] != "OTC"
                item["price_set"] = row["official_price"] is not None
                result.append(item)
            return result

    def profiles_list(self, actor):
        self._require(actor)
        with self.db.read() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT profile_id, conditions FROM storage_profiles ORDER BY profile_id")]

    def drugs_detail(self, actor, drug_id):
        self._require(actor)
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.read() as conn:
            drug = conn.execute(
                """SELECT d.*, p.conditions FROM drugs d
                   JOIN storage_profiles p ON p.profile_id=d.storage_profile_id
                   WHERE d.drug_id=?""", (drug_id,)).fetchone()
            if drug is None:
                raise QanunError("دارو پیدا نشد.")
            batches = []
            for row in conn.execute(
                    """SELECT b.*, bal.physical_qty, l.name AS shelf_name
                       FROM batches b JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       JOIN storage_locations l ON l.location_id=b.shelf_id
                       WHERE b.drug_id=? ORDER BY b.expiry_date, b.received_at, b.receipt_id""",
                    (drug_id,)):
                item = dict(row)
                item["days_left"] = days_until(row["expiry_date"])
                item["sellable"] = (row["status"] == "active" and item["days_left"] >= 0
                                    and row["physical_qty"] > 0)
                batches.append(item)
            alternatives = self._alternatives(conn, drug_id)
        return {"drug": dict(drug), "batches": batches, "alternatives": alternatives}

    def _alternatives(self, conn, drug_id):
        rows = conn.execute(
            """SELECT DISTINCT CASE WHEN s.original_drug_id=? THEN s.alternative_drug_id
                       ELSE s.original_drug_id END AS other_id,
                   s.direction, d.brand_name, d.official_price,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.drug_id=d.drug_id AND b.status='active' AND bal.physical_qty>0
                         AND b.expiry_date>=?),0) AS stock
               FROM drug_substitutions s JOIN drugs d ON d.drug_id =
                    CASE WHEN s.original_drug_id=? THEN s.alternative_drug_id ELSE s.original_drug_id END
               WHERE (s.original_drug_id=? AND s.direction IN ('oneWay','twoWay'))
                  OR (s.alternative_drug_id=? AND s.direction='twoWay')
               ORDER BY d.brand_name""",
            (drug_id, today(), drug_id, drug_id, drug_id))
        return [dict(row) for row in rows]

    def drugs_create(self, actor, data):
        self._require(actor, "pharmacist")
        with self.db.transaction() as conn:
            values = self._drug_values(conn, data, None, actor)
            cursor = conn.execute(
                """INSERT INTO drugs(drug_code,barcode,brand_name,generic_name,manufacturer,dose,form,
                   category,storage_profile_id,official_price,min_stock,max_purchase_qty,is_active)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (values["drug_code"], values["barcode"], values["brand_name"], values["generic_name"],
                 values["manufacturer"], values["dose"], values["form"], values["category"],
                 values["storage_profile_id"], values["official_price"], values["min_stock"],
                 values["max_purchase_qty"], values["is_active"]))
            audit(conn, actor, "drug_create", f"ثبت دارو: {values['brand_name']}",
                  drug_id=cursor.lastrowid)
            return cursor.lastrowid

    def drugs_update(self, actor, drug_id, data):
        self._require(actor, "pharmacist")
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.transaction() as conn:
            previous = conn.execute("SELECT * FROM drugs WHERE drug_id=?", (drug_id,)).fetchone()
            if previous is None:
                raise QanunError("دارو پیدا نشد.")
            values = self._drug_values(conn, data, dict(previous), actor)
            conn.execute(
                """UPDATE drugs SET drug_code=?,barcode=?,brand_name=?,generic_name=?,manufacturer=?,
                   dose=?,form=?,category=?,storage_profile_id=?,official_price=?,min_stock=?,
                   max_purchase_qty=?,is_active=? WHERE drug_id=?""",
                (values["drug_code"], values["barcode"], values["brand_name"], values["generic_name"],
                 values["manufacturer"], values["dose"], values["form"], values["category"],
                 values["storage_profile_id"], values["official_price"], values["min_stock"],
                 values["max_purchase_qty"], values["is_active"], drug_id))
            name = values["brand_name"]
            if previous["official_price"] != values["official_price"]:
                audit(conn, actor, "price_change",
                      f"تغییر قیمت {name} از {previous['official_price']} به {values['official_price']} ریال",
                      drug_id=drug_id)
            elif previous["is_active"] and not values["is_active"]:
                audit(conn, actor, "drug_archive", f"غیرفعال‌سازی دارو: {name}", drug_id=drug_id)
            else:
                audit(conn, actor, "drug_update", f"ویرایش دارو: {name}", drug_id=drug_id)

    def _drug_values(self, conn, data, existing, actor):
        values = dict(existing or {})
        values.update(data)
        values["drug_code"] = text(values.get("drug_code"), "کد دارو")
        values["barcode"] = text(values.get("barcode"), "بارکد")
        values["brand_name"] = text(values.get("brand_name"), "نام تجاری")
        values["generic_name"] = text(values.get("generic_name"), "نام ژنریک")
        values["manufacturer"] = text(values.get("manufacturer"), "شرکت سازنده")
        values["dose"] = text(values.get("dose"), "دوز")
        values["form"] = text(values.get("form"), "شکل دارویی")
        if values.get("category") not in CATEGORIES:
            raise QanunError("دسته دارو معتبر نیست.")
        profile_id = whole(values.get("storage_profile_id"), "شرایط نگهداری", 1)
        if conn.execute("SELECT 1 FROM storage_profiles WHERE profile_id=?",
                        (profile_id,)).fetchone() is None:
            raise QanunError("شرایط نگهداری پیدا نشد.")
        values["storage_profile_id"] = profile_id
        for key in ("official_price", "min_stock", "max_purchase_qty"):
            if key in data and actor["role"] != "manager":
                raise PermissionDenied("تغییر قیمت، حداقل موجودی و سقف خرید فقط در اختیار مدیر است.")
        price = values.get("official_price")
        values["official_price"] = None if price is None else whole(price, "قیمت مصوب")
        values["min_stock"] = whole(values.get("min_stock") or 0, "حداقل موجودی")
        cap = values.get("max_purchase_qty")
        values["max_purchase_qty"] = None if cap is None else whole(cap, "سقف خرید", 1)
        values["is_active"] = 1 if values.get("is_active", True) else 0
        return values

    def drugs_set_price(self, actor, drug_id, price):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("تنها مدیر می‌تواند قیمت فروش را تغییر دهد.")
        drug_id = whole(drug_id, "شناسه دارو", 1)
        price = whole(price, "قیمت مصوب")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT brand_name, official_price FROM drugs WHERE drug_id=?",
                               (drug_id,)).fetchone()
            if row is None:
                raise QanunError("دارو پیدا نشد.")
            conn.execute("UPDATE drugs SET official_price=? WHERE drug_id=?", (price, drug_id))
            audit(conn, actor, "price_change",
                  f"تغییر قیمت {row['brand_name']} از {row['official_price']} به {price} ریال",
                  drug_id=drug_id)

    def drugs_deactivate(self, actor, drug_id):
        self._require(actor, "pharmacist")
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.transaction() as conn:
            row = conn.execute("SELECT brand_name FROM drugs WHERE drug_id=?",
                               (drug_id,)).fetchone()
            if row is None:
                raise QanunError("دارو پیدا نشد.")
            conn.execute("UPDATE drugs SET is_active=0 WHERE drug_id=?", (drug_id,))
            audit(conn, actor, "drug_archive", f"غیرفعال‌سازی دارو: {row['brand_name']}",
                  drug_id=drug_id)

    # ---- substitutions ------------------------------------------------------------

    def substitutions_list(self, actor, drug_id):
        self._require(actor)
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT s.original_drug_id, s.alternative_drug_id, s.direction,
                   CASE WHEN s.original_drug_id=? THEN s.alternative_drug_id ELSE s.original_drug_id END AS other_id,
                   d.brand_name AS other_name
                   FROM drug_substitutions s JOIN drugs d ON d.drug_id =
                        CASE WHEN s.original_drug_id=? THEN s.alternative_drug_id ELSE s.original_drug_id END
                   WHERE s.original_drug_id=? OR (s.alternative_drug_id=? AND s.direction='twoWay')""",
                (drug_id, drug_id, drug_id, drug_id))
            return [dict(row) for row in rows]

    def substitutions_set(self, actor, original_drug_id, alternative_drug_id, direction):
        self._require(actor, "pharmacist")
        original_drug_id = whole(original_drug_id, "داروی اصلی", 1)
        alternative_drug_id = whole(alternative_drug_id, "داروی جایگزین", 1)
        if original_drug_id == alternative_drug_id:
            raise QanunError("دارو نمی‌تواند جایگزین خودش باشد.")
        if direction not in ("oneWay", "twoWay"):
            raise QanunError("نوع جایگزینی معتبر نیست.")
        with self.db.transaction() as conn:
            for drug in (original_drug_id, alternative_drug_id):
                if conn.execute("SELECT 1 FROM drugs WHERE drug_id=?", (drug,)).fetchone() is None:
                    raise QanunError("دارو پیدا نشد.")
            conn.execute(
                """DELETE FROM drug_substitutions WHERE
                   (original_drug_id=? AND alternative_drug_id=?)
                   OR (original_drug_id=? AND alternative_drug_id=?)""",
                (original_drug_id, alternative_drug_id, alternative_drug_id, original_drug_id))
            conn.execute(
                "INSERT INTO drug_substitutions(original_drug_id,alternative_drug_id,direction) VALUES (?,?,?)",
                (original_drug_id, alternative_drug_id, direction))
            audit(conn, actor, "substitution_set",
                  f"تعریف جایگزینی {original_drug_id} و {alternative_drug_id} ({direction})",
                  drug_id=original_drug_id)

    def substitutions_remove(self, actor, original_drug_id, alternative_drug_id):
        self._require(actor, "pharmacist")
        with self.db.transaction() as conn:
            conn.execute(
                """DELETE FROM drug_substitutions WHERE
                   (original_drug_id=? AND alternative_drug_id=?)
                   OR (original_drug_id=? AND alternative_drug_id=?)""",
                (original_drug_id, alternative_drug_id, alternative_drug_id, original_drug_id))
            audit(conn, actor, "substitution_remove", "حذف جایگزینی دارو",
                  drug_id=original_drug_id)

    # ---- warehouse layout ---------------------------------------------------------

    def locations_list(self, actor):
        self._require(actor)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT l.*,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.shelf_id=l.location_id AND bal.physical_qty>0),0) AS units,
                   (SELECT group_concat(lp.profile_id) FROM location_profiles lp
                       WHERE lp.location_id=l.location_id) AS profile_ids
                   FROM storage_locations l ORDER BY l.kind, l.name""")
            return [dict(row) for row in rows]

    def locations_create(self, actor, name, kind="shelf", description="", profile_ids=None):
        self._require(actor, "warehouseKeeper")
        name = text(name, "نام محل")
        if kind not in ("warehouse", "section", "shelf"):
            raise QanunError("نوع محل معتبر نیست.")
        profile_ids = [whole(item, "شرایط نگهداری", 1) for item in (profile_ids or [])]
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO storage_locations(name,kind,description) VALUES (?,?,?)",
                (name, kind, (description or "").strip()))
            for profile_id in profile_ids:
                if conn.execute("SELECT 1 FROM storage_profiles WHERE profile_id=?",
                                (profile_id,)).fetchone():
                    conn.execute("INSERT INTO location_profiles(location_id,profile_id) VALUES (?,?)",
                                 (cursor.lastrowid, profile_id))
            audit(conn, actor, "location_create", f"ثبت محل: {name}")
            return cursor.lastrowid

    def locations_suggest(self, actor, drug_id):
        self._require(actor)
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT l.location_id, l.name,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.shelf_id=l.location_id AND bal.physical_qty>0),0) AS units
                   FROM storage_locations l
                   JOIN location_profiles lp ON lp.location_id=l.location_id
                   WHERE l.kind='shelf' AND lp.profile_id=
                         (SELECT storage_profile_id FROM drugs WHERE drug_id=?)
                   ORDER BY units, l.location_id""", (drug_id,))
            result = []
            for row in rows:
                item = dict(row)
                item["is_empty"] = row["units"] == 0
                result.append(item)
            return result

    def locations_move_batch(self, actor, receipt_id, shelf_id):
        self._require(actor, "warehouseKeeper")
        receipt_id = whole(receipt_id, "شناسه سری", 1)
        shelf_id = whole(shelf_id, "شناسه قفسه", 1)
        with self.db.transaction() as conn:
            batch = conn.execute("SELECT * FROM batches WHERE receipt_id=?",
                                 (receipt_id,)).fetchone()
            if batch is None:
                raise QanunError("سری پیدا نشد.")
            if conn.execute("SELECT 1 FROM compatible_shelves WHERE drug_id=? AND shelf_id=?",
                            (batch["drug_id"], shelf_id)).fetchone() is None:
                raise QanunError("قفسهٔ انتخاب‌شده با شرایط نگهداری دارو سازگار نیست.")
            conn.execute("UPDATE batches SET shelf_id=? WHERE receipt_id=?", (shelf_id, receipt_id))
            audit(conn, actor, "batch_move", f"جابه‌جایی سری {batch['lot_number']}",
                  receipt_id=receipt_id)

    # ---- receipts and withdrawals -------------------------------------------------

    def stock_receive(self, actor, drug_id, lot_number, expiry_date, quantity, purchase_price,
                      supplier, shelf_id):
        self._require(actor, "warehouseKeeper")
        drug_id = whole(drug_id, "شناسه دارو", 1)
        shelf_id = whole(shelf_id, "شناسه قفسه", 1)
        lot_number = text(lot_number, "شماره سری")
        quantity = whole(quantity, "تعداد", 1)
        purchase_price = whole(purchase_price, "قیمت خرید")
        supplier = text(supplier, "نام تأمین‌کننده")
        try:
            expiry = date.fromisoformat(text(expiry_date, "تاریخ انقضا"))
        except ValueError:
            raise QanunError("تاریخ انقضا را به شکل سال-ماه-روز وارد کنید.") from None
        if expiry < date.today():
            raise QanunError("سری منقضی قابل ورود به انبار نیست.")
        with self.db.transaction() as conn:
            drug = conn.execute("SELECT * FROM drugs WHERE drug_id=?", (drug_id,)).fetchone()
            if drug is None or not drug["is_active"]:
                raise QanunError("برای ورود انبار یک داروی فعال انتخاب کنید.")
            if conn.execute("SELECT 1 FROM compatible_shelves WHERE drug_id=? AND shelf_id=?",
                            (drug_id, shelf_id)).fetchone() is None:
                raise QanunError("قفسهٔ انتخاب‌شده با شرایط نگهداری دارو سازگار نیست.")
            cursor = conn.execute(
                """INSERT INTO batches(drug_id,shelf_id,received_by,lot_number,received_at,expiry_date,
                   received_qty,purchase_price,supplier_name) VALUES (?,?,?,?,?,?,?,?,?)""",
                (drug_id, shelf_id, actor["user_id"], lot_number, now_text(), expiry.isoformat(),
                 quantity, purchase_price, supplier))
            receipt_id = cursor.lastrowid
            audit(conn, actor, "receipt",
                  f"ورود {quantity} واحد {drug['brand_name']}، سری {lot_number} از {supplier}",
                  receipt_id=receipt_id, drug_id=drug_id, delta=quantity)
        warning = "سری نزدیک به انقضا است." if (expiry - date.today()).days <= 60 else None
        return {"receipt_id": receipt_id, "warning": warning}

    def stock_batches(self, actor, drug_id):
        self._require(actor)
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT b.*, bal.physical_qty, l.name AS shelf_name
                   FROM batches b JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN storage_locations l ON l.location_id=b.shelf_id
                   WHERE b.drug_id=? ORDER BY b.expiry_date, b.received_at, b.receipt_id""",
                (drug_id,))
            result = []
            for row in rows:
                item = dict(row)
                item["days_left"] = days_until(row["expiry_date"])
                item["sellable"] = (row["status"] == "active" and item["days_left"] >= 0
                                    and row["physical_qty"] > 0)
                result.append(item)
            return result

    def stock_exit(self, actor, receipt_id=None, quantity=None, reason=None,
                   exit_type="مصرف داخلی", drug_id=None):
        self._require(actor, "warehouseKeeper")
        quantity = whole(quantity, "تعداد", 1)
        reason = text(reason, "دلیل خروج")
        exit_type = text(exit_type, "نوع خروج")
        if "ضایعات" in exit_type:
            raise QanunError("ثبت ضایعات فقط از مسیر مرجوعی و ضایعات انجام می‌شود.")
        when = now_text()
        with self.db.transaction() as conn:
            if receipt_id is not None:
                receipt_id = whole(receipt_id, "شناسه سری", 1)
                row = conn.execute(
                    """SELECT b.*, bal.physical_qty, d.brand_name FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       JOIN drugs d ON d.drug_id=b.drug_id WHERE b.receipt_id=?""",
                    (receipt_id,)).fetchone()
                if row is None:
                    raise QanunError("سری پیدا نشد.")
                if row["status"] != "active" or row["expiry_date"] < today():
                    raise QanunError("خروج از سری غیرفعال یا منقضی مجاز نیست.")
                if quantity > row["physical_qty"]:
                    raise QanunError("موجودی این سری کافی نیست.")
                taken = [{"receipt_id": row["receipt_id"], "drug_id": row["drug_id"],
                          "brand_name": row["brand_name"], "quantity": quantity,
                          "selection_mode": "manual"}]
            else:
                drug_id = whole(drug_id, "شناسه دارو", 1)
                drug = conn.execute("SELECT brand_name FROM drugs WHERE drug_id=?",
                                    (drug_id,)).fetchone()
                if drug is None:
                    raise QanunError("دارو پیدا نشد.")
                rows = conn.execute(
                    """SELECT b.receipt_id, b.drug_id, bal.physical_qty
                       FROM batches b JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.drug_id=? AND b.status='active' AND bal.physical_qty>0
                         AND b.expiry_date>=?
                       ORDER BY b.expiry_date, b.received_at, b.receipt_id""",
                    (drug_id, today())).fetchall()
                taken = []
                remaining = quantity
                for row in rows:
                    if remaining == 0:
                        break
                    take = min(remaining, row["physical_qty"])
                    taken.append({"receipt_id": row["receipt_id"], "drug_id": row["drug_id"],
                                  "brand_name": drug["brand_name"], "quantity": take,
                                  "selection_mode": "FEFO"})
                    remaining -= take
                if remaining:
                    raise QanunError(f"موجودی قابل خروج {drug['brand_name']} کافی نیست "
                                     f"({remaining} واحد کم است).")
            for row in taken:
                conn.execute(
                    """INSERT INTO non_sale_exits(receipt_id,recorded_by,exit_type,quantity,reason,
                       recorded_at,selection_mode) VALUES (?,?,?,?,?,?,?)""",
                    (row["receipt_id"], actor["user_id"], exit_type, row["quantity"], reason,
                     when, row["selection_mode"]))
                mode = "دستی" if row["selection_mode"] == "manual" else "FEFO"
                audit(conn, actor, "non_sale_exit",
                      f"خروج {row['quantity']} واحد {row['brand_name']} ({exit_type}، {mode}): {reason}",
                      receipt_id=row["receipt_id"], drug_id=row["drug_id"],
                      delta=-row["quantity"], when=when)

    # ---- sales --------------------------------------------------------------------

    def _plan_sale(self, conn, items, issued_at):
        if not isinstance(items, list) or not items:
            raise QanunError("سبد فروش خالی است.")
        lines = []
        totals = {}
        allocated = {}
        for item in items:
            drug_id = whole(item.get("drug_id"), "شناسه دارو", 1)
            quantity = whole(item.get("quantity"), "تعداد", 1)
            drug = conn.execute("SELECT * FROM drugs WHERE drug_id=?", (drug_id,)).fetchone()
            if drug is None or not drug["is_active"]:
                raise QanunError("داروی انتخاب‌شده فعال نیست.")
            if drug["official_price"] is None:
                raise QanunError(f"قیمت فروش {drug['brand_name']} هنوز تعیین نشده است.")
            prescription = (item.get("prescription_no") or "").strip() or None
            if drug["category"] != "OTC" and prescription is None:
                raise QanunError(f"شماره نسخه برای {drug['brand_name']} الزامی است.")
            totals[drug_id] = totals.get(drug_id, 0) + quantity
            manual = item.get("receipt_id")
            if manual:
                batch = conn.execute(
                    """SELECT b.*, bal.physical_qty, l.name AS shelf_name FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       JOIN storage_locations l ON l.location_id=b.shelf_id
                       WHERE b.receipt_id=? AND b.drug_id=?""",
                    (whole(manual, "شناسه سری", 1), drug_id)).fetchone()
                available = (batch["physical_qty"] - allocated.get(batch["receipt_id"], 0)
                             if batch is not None else 0)
                if (batch is None or batch["status"] != "active"
                        or batch["expiry_date"] < issued_at[:10]
                        or available < quantity):
                    raise StockShortage(
                        f"سری انتخاب‌شده برای {drug['brand_name']} موجودی کافی ندارد.",
                        self._alternatives(conn, drug_id))
                taken = [{"receipt_id": batch["receipt_id"], "shelf_id": batch["shelf_id"],
                          "shelf_name": batch["shelf_name"], "quantity": quantity,
                          "selection_mode": "manual", "drug_id": drug_id,
                          "drug_name": drug["brand_name"]}]
            else:
                rows = conn.execute(
                    """SELECT b.receipt_id, b.shelf_id, l.name AS shelf_name, bal.physical_qty
                       FROM batches b JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       JOIN storage_locations l ON l.location_id=b.shelf_id
                       WHERE b.drug_id=? AND b.status='active' AND bal.physical_qty>0
                         AND b.expiry_date>=?
                       ORDER BY b.expiry_date, b.received_at, b.receipt_id""",
                    (drug_id, issued_at[:10]))
                taken = []
                remaining = quantity
                for row in rows:
                    if remaining == 0:
                        break
                    available = row["physical_qty"] - allocated.get(row["receipt_id"], 0)
                    if available <= 0:
                        continue
                    take = min(remaining, available)
                    taken.append({"receipt_id": row["receipt_id"], "shelf_id": row["shelf_id"],
                                  "shelf_name": row["shelf_name"], "quantity": take,
                                  "selection_mode": "FEFO", "drug_id": drug_id,
                                  "drug_name": drug["brand_name"]})
                    remaining -= take
                if remaining:
                    raise StockShortage(
                        f"موجودی قابل فروش {drug['brand_name']} کافی نیست ({remaining} واحد کم است).",
                        self._alternatives(conn, drug_id))
            for line in taken:
                allocated[line["receipt_id"]] = allocated.get(line["receipt_id"], 0) + line["quantity"]
                line["unit_sale_price"] = drug["official_price"]
                line["prescription_no"] = prescription
                lines.append(line)
        for drug_id, total in totals.items():
            drug = conn.execute("SELECT brand_name, max_purchase_qty FROM drugs WHERE drug_id=?",
                               (drug_id,)).fetchone()
            if drug["max_purchase_qty"] is not None and total > drug["max_purchase_qty"]:
                raise QanunError(
                    f"سقف خرید {drug['brand_name']} برابر {drug['max_purchase_qty']} عدد است.")
        return lines

    def sales_quote(self, actor, items, national_id=None):
        self._require(actor, "pharmacist")
        try:
            with self.db.read() as conn:
                lines = self._plan_sale(conn, items, now_text())
        except StockShortage as error:
            return {"ok": False, "message": str(error), "alternatives": error.alternatives}
        total = sum(line["quantity"] * line["unit_sale_price"] for line in lines)
        return {"ok": True, "lines": lines, "total": total}

    def sales_commit(self, actor, items, national_id=None):
        self._require(actor, "pharmacist")
        issued_at = now_text()
        with self.db.transaction() as conn:
            lines = self._plan_sale(conn, items, issued_at)
            patient_id = None
            if national_id:
                patient_id = self._patient(conn, national_id)
            prefix = "INV-" + issued_at[:10].replace("-", "")
            number = conn.execute(
                "SELECT COUNT(*) FROM sales_invoices WHERE invoice_no LIKE ?",
                (prefix + "%",)).fetchone()[0] + 1
            invoice_no = f"{prefix}-{number:04d}"
            while conn.execute("SELECT 1 FROM sales_invoices WHERE invoice_no=?",
                               (invoice_no,)).fetchone():
                number += 1
                invoice_no = f"{prefix}-{number:04d}"
            conn.execute(
                "INSERT INTO sales_invoices(invoice_no,issued_at,issued_by,patient_id) VALUES (?,?,?,?)",
                (invoice_no, issued_at, actor["user_id"], patient_id))
            for line in lines:
                conn.execute(
                    """INSERT INTO invoice_lines(invoice_no,receipt_id,shelf_at_sale_id,quantity,
                       unit_sale_price,prescription_no,selection_mode) VALUES (?,?,?,?,?,?,?)""",
                    (invoice_no, line["receipt_id"], line["shelf_id"], line["quantity"],
                     line["unit_sale_price"], line["prescription_no"], line["selection_mode"]))
                manual = "، انتخاب دستی سری" if line["selection_mode"] == "manual" else ""
                audit(conn, actor, "sale",
                      f"فروش {line['quantity']} واحد {line['drug_name']} در فاکتور {invoice_no}{manual}",
                      receipt_id=line["receipt_id"], drug_id=line["drug_id"],
                      delta=-line["quantity"], when=issued_at)
            total = sum(line["quantity"] * line["unit_sale_price"] for line in lines)
            return {"invoice_no": invoice_no, "total": total, "lines": lines}

    def _patient(self, conn, national_id):
        national_id = str(national_id).strip()
        if len(national_id) != 10 or not national_id.isdigit():
            raise QanunError("کد ملی باید ده رقم باشد.")
        row = conn.execute("SELECT * FROM users WHERE role='patient' AND national_id=?",
                           (national_id,)).fetchone()
        if row:
            return row["user_id"]
        conn.execute("INSERT INTO users(role,national_id) VALUES ('patient',?)", (national_id,))
        return conn.execute("SELECT user_id FROM users WHERE national_id=?",
                            (national_id,)).fetchone()[0]

    def sales_invoices(self, actor, date_from=None, date_to=None):
        self._require(actor, allow_patient=True)
        if date_from is None:
            date_from = ("0001-01-01" if actor["role"] == "patient"
                         else (date.today() - timedelta(days=30)).isoformat())
        date_to = date_to or today()
        clause = "" if actor["role"] != "patient" else " AND h.patient_id=?"
        params = [date_from, date_to] + ([actor["user_id"]] if clause else [])
        with self.db.read() as conn:
            rows = conn.execute(
                f"""SELECT h.invoice_no, h.issued_at, u.full_name AS issuer,
                    p.national_id AS patient_national_id,
                    COALESCE((SELECT SUM(l.quantity*l.unit_sale_price) FROM invoice_lines l
                              WHERE l.invoice_no=h.invoice_no),0) AS total
                    FROM sales_invoices h JOIN users u ON u.user_id=h.issued_by
                    LEFT JOIN users p ON p.user_id=h.patient_id
                    WHERE substr(h.issued_at,1,10) BETWEEN ? AND ?{clause}
                    ORDER BY h.issued_at DESC, h.invoice_no DESC""", params)
            return [dict(row) for row in rows]

    def sales_detail(self, actor, invoice_no):
        self._require(actor, allow_patient=True)
        with self.db.read() as conn:
            header = conn.execute(
                """SELECT h.*, u.full_name AS issuer, p.national_id AS patient_national_id
                   FROM sales_invoices h JOIN users u ON u.user_id=h.issued_by
                   LEFT JOIN users p ON p.user_id=h.patient_id WHERE h.invoice_no=?""",
                (invoice_no,)).fetchone()
            if header is None:
                raise QanunError("فاکتور پیدا نشد.")
            if actor["role"] == "patient" and header["patient_id"] != actor["user_id"]:
                raise PermissionDenied("این فاکتور به شما تعلق ندارد.")
            rows = conn.execute(
                """SELECT l.line_id, l.receipt_id, l.quantity, l.unit_sale_price, l.prescription_no,
                   l.selection_mode, b.lot_number, b.expiry_date, d.brand_name, d.drug_code,
                   s.name AS shelf_name,
                   l.quantity - COALESCE((SELECT SUM(r.quantity) FROM customer_returns r
                                          WHERE r.line_id=l.line_id),0) AS returnable
                   FROM invoice_lines l JOIN batches b ON b.receipt_id=l.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN storage_locations s ON s.location_id=l.shelf_at_sale_id
                   WHERE l.invoice_no=? ORDER BY l.line_id""", (invoice_no,))
            lines = [dict(row) for row in rows]
        total = sum(line["quantity"] * line["unit_sale_price"] for line in lines)
        header = dict(header)
        if actor["role"] == "patient":
            header = {key: header[key] for key in
                      ("invoice_no", "issued_at", "issuer", "patient_national_id")}
            lines = [{key: line[key] for key in ("brand_name", "quantity", "unit_sale_price")}
                     for line in lines]
        return {"header": header, "lines": lines, "total": total}

    # ---- returns and waste --------------------------------------------------------

    def returns_create(self, actor, line_id, quantity, item_condition, reason=None):
        self._require(actor, "pharmacist")
        line_id = whole(line_id, "شناسه قلم", 1)
        quantity = whole(quantity, "تعداد", 1)
        if item_condition not in ("sound", "damaged"):
            raise QanunError("وضعیت داروی مرجوعی معتبر نیست.")
        reason = (reason or "").strip() or None
        when = now_text()
        with self.db.transaction() as conn:
            row = conn.execute(
                """SELECT l.*, b.expiry_date, b.drug_id, d.brand_name,
                   l.quantity - COALESCE((SELECT SUM(r.quantity) FROM customer_returns r
                                          WHERE r.line_id=l.line_id),0) AS remaining
                   FROM invoice_lines l JOIN batches b ON b.receipt_id=l.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id WHERE l.line_id=?""",
                (line_id,)).fetchone()
            if row is None:
                raise QanunError("قلم فاکتور پیدا نشد.")
            if quantity > row["remaining"]:
                raise QanunError("تعداد مرجوعی بیش از مقدار قابل بازگشت است.")
            restock = item_condition == "sound" and row["expiry_date"] >= today()
            outcome = "restock" if restock else "waste"
            if outcome == "waste" and not reason:
                raise QanunError("برای ثبت ضایعات دلیل را وارد کنید.")
            cursor = conn.execute(
                """INSERT INTO customer_returns(line_id,recorded_by,quantity,item_condition,outcome,
                   recorded_at,reason) VALUES (?,?,?,?,?,?,?)""",
                (line_id, actor["user_id"], quantity, item_condition, outcome, when, reason))
            return_id = cursor.lastrowid
            if outcome == "waste":
                if actor["role"] == "manager":
                    conn.execute(
                        """INSERT INTO waste_records(receipt_id,source_return_id,submitted_by,
                           finalized_by,quantity,reason,status,recorded_at,finalized_at)
                           VALUES (?,?,?,?,?,?,'final',?,?)""",
                        (row["receipt_id"], return_id, actor["user_id"], actor["user_id"],
                         quantity, reason, when, when))
                else:
                    conn.execute(
                        """INSERT INTO waste_records(receipt_id,source_return_id,submitted_by,
                           quantity,reason,status,recorded_at) VALUES (?,?,?,?,?,'pending',?)""",
                        (row["receipt_id"], return_id, actor["user_id"], quantity, reason, when))
            audit(conn, actor, "return",
                  f"مرجوعی {quantity} واحد {row['brand_name']} ({item_condition})",
                  receipt_id=row["receipt_id"], drug_id=row["drug_id"],
                  delta=quantity if restock else 0, when=when)
            return {"outcome": outcome, "return_id": return_id}

    def waste_list(self, actor):
        self._require(actor, "pharmacist")
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT w.*, d.brand_name, b.lot_number, u.full_name AS submitted_name,
                   m.full_name AS finalized_name
                   FROM waste_records w JOIN batches b ON b.receipt_id=w.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN users u ON u.user_id=w.submitted_by
                   LEFT JOIN users m ON m.user_id=w.finalized_by
                   ORDER BY w.status='final', w.recorded_at DESC""")
            return [dict(row) for row in rows]

    def waste_request(self, actor, receipt_id, quantity, reason):
        self._require(actor, "pharmacist", allow_manager=False)
        if actor["role"] != "pharmacist":
            raise PermissionDenied("درخواست ضایعات فقط توسط داروساز ثبت می‌شود.")
        receipt_id = whole(receipt_id, "شناسه سری", 1)
        quantity = whole(quantity, "تعداد", 1)
        reason = text(reason, "دلیل ضایعات")
        when = now_text()
        with self.db.transaction() as conn:
            row = conn.execute(
                """SELECT b.*, bal.physical_qty, d.brand_name FROM batches b
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id WHERE b.receipt_id=?""",
                (receipt_id,)).fetchone()
            if row is None:
                raise QanunError("سری پیدا نشد.")
            if quantity > row["physical_qty"]:
                raise QanunError("موجودی این سری کافی نیست.")
            conn.execute(
                """INSERT INTO waste_records(receipt_id,submitted_by,quantity,reason,status,recorded_at)
                   VALUES (?,?,?,?,'pending',?)""",
                (receipt_id, actor["user_id"], quantity, reason, when))
            audit(conn, actor, "waste_request",
                  f"درخواست ضایعات {quantity} واحد {row['brand_name']}",
                  receipt_id=receipt_id, drug_id=row["drug_id"], delta=0, when=when)

    def waste_finalize(self, actor, waste_id):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("تأیید ضایعات فقط در اختیار مدیر است.")
        waste_id = whole(waste_id, "شناسه ضایعات", 1)
        when = now_text()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM waste_records WHERE waste_id=?",
                               (waste_id,)).fetchone()
            if row is None or row["status"] != "pending":
                raise QanunError("درخواست ضایعات در انتظار تأیید پیدا نشد.")
            if row["source_return_id"] is None:
                balance = conn.execute(
                    "SELECT physical_qty FROM batch_balances WHERE receipt_id=?",
                    (row["receipt_id"],)).fetchone()
                if balance is None or balance["physical_qty"] < row["quantity"]:
                    raise QanunError("موجودی این سری برای ثبت ضایعات کافی نیست.")
            conn.execute(
                "UPDATE waste_records SET status='final', finalized_by=?, finalized_at=? WHERE waste_id=?",
                (actor["user_id"], when, waste_id))
            delta = 0 if row["source_return_id"] else -row["quantity"]
            audit(conn, actor, "waste_final",
                  f"تأیید ضایعات {row['quantity']} واحد", receipt_id=row["receipt_id"],
                  delta=delta, when=when)

    def waste_create(self, actor, receipt_id, quantity, reason):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ثبت مستقیم ضایعات فقط در اختیار مدیر است.")
        receipt_id = whole(receipt_id, "شناسه سری", 1)
        quantity = whole(quantity, "تعداد", 1)
        reason = text(reason, "دلیل ضایعات")
        when = now_text()
        with self.db.transaction() as conn:
            row = conn.execute(
                """SELECT b.drug_id, bal.physical_qty, d.brand_name FROM batches b
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id WHERE b.receipt_id=?""",
                (receipt_id,)).fetchone()
            if row is None:
                raise QanunError("سری پیدا نشد.")
            if quantity > row["physical_qty"]:
                raise QanunError("موجودی این سری کافی نیست.")
            conn.execute(
                """INSERT INTO waste_records(receipt_id,submitted_by,finalized_by,quantity,reason,
                   status,recorded_at,finalized_at) VALUES (?,?,?,?,?,'final',?,?)""",
                (receipt_id, actor["user_id"], actor["user_id"], quantity, reason, when, when))
            audit(conn, actor, "waste_create",
                  f"ثبت ضایعات {quantity} واحد {row['brand_name']}: {reason}",
                  receipt_id=receipt_id, drug_id=row["drug_id"], delta=-quantity, when=when)

    # ---- dashboard and reports ----------------------------------------------------

    def dashboard(self, actor):
        self._require(actor)
        with self.db.read() as conn:
            drugs = conn.execute("SELECT COUNT(*) FROM drugs WHERE is_active=1").fetchone()[0]
            units = conn.execute(
                """SELECT COALESCE(SUM(bal.physical_qty),0) FROM batches b
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   WHERE b.status='active' AND bal.physical_qty>0""").fetchone()[0]
            near = conn.execute(
                """SELECT d.brand_name, b.lot_number, b.expiry_date, bal.physical_qty, l.name AS shelf_name
                   FROM batches b JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN storage_locations l ON l.location_id=b.shelf_id
                   WHERE b.status='active' AND bal.physical_qty>0 AND b.expiry_date <= ?
                   ORDER BY b.expiry_date""",
                ((date.today() + timedelta(days=60)).isoformat(),))
            low_rows = []
            for row in conn.execute(
                    """SELECT d.brand_name, d.min_stock,
                       COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                           JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                           WHERE b.drug_id=d.drug_id AND b.status='active' AND bal.physical_qty>0
                             AND b.expiry_date>=?),0) AS stock
                       FROM drugs d WHERE d.is_active=1 ORDER BY d.brand_name""", (today(),)):
                if row["stock"] < row["min_stock"]:
                    low_rows.append(dict(row))
            pending = conn.execute(
                "SELECT COUNT(*) FROM waste_records WHERE status='pending'").fetchone()[0]
        near_rows = []
        for row in near:
            item = dict(row)
            item["days_left"] = days_until(row["expiry_date"])
            near_rows.append(item)
        return {"drugs": drugs, "units": units, "near": near_rows, "low": low_rows,
                "pending_waste": pending}

    def reports_stock(self, actor):
        self._require(actor, "warehouseKeeper")
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT d.brand_name, b.lot_number, l.name AS shelf_name, b.expiry_date,
                   bal.physical_qty, b.purchase_price
                   FROM batches b JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN storage_locations l ON l.location_id=b.shelf_id
                   WHERE bal.physical_qty>0 ORDER BY d.brand_name, b.expiry_date""")
            return [dict(row) for row in rows]

    def reports_expiring(self, actor, days=60):
        self._require(actor, "warehouseKeeper")
        days = whole(days, "بازه", 0)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT d.brand_name, b.lot_number, l.name AS shelf_name, b.expiry_date,
                   bal.physical_qty,
                   CAST(julianday(b.expiry_date)-julianday('now','localtime') AS INTEGER) AS days_left
                   FROM batches b JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN storage_locations l ON l.location_id=b.shelf_id
                   WHERE bal.physical_qty>0 AND b.status='active' AND b.expiry_date <= ?
                   ORDER BY b.expiry_date""",
                ((date.today() + timedelta(days=days)).isoformat(),))
            return [dict(row) for row in rows]

    def reports_intake(self, actor, date_from=None, date_to=None):
        self._require(actor, "warehouseKeeper")
        date_from = date_from or (date.today() - timedelta(days=30)).isoformat()
        date_to = date_to or today()
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT b.received_at, d.brand_name, b.lot_number, b.received_qty,
                   b.purchase_price, b.supplier_name, u.full_name AS receiver
                   FROM batches b JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN users u ON u.user_id=b.received_by
                   WHERE substr(b.received_at,1,10) BETWEEN ? AND ?
                   ORDER BY b.received_at DESC""", (date_from, date_to))
            return [dict(row) for row in rows]

    def reports_sales(self, actor, date_from=None, date_to=None):
        self._require(actor, "pharmacist")
        date_from = date_from or (date.today() - timedelta(days=30)).isoformat()
        date_to = date_to or today()
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT h.invoice_no, h.issued_at, d.brand_name, l.quantity, l.unit_sale_price,
                   l.quantity*l.unit_sale_price AS subtotal, u.full_name AS issuer
                   FROM sales_invoices h JOIN invoice_lines l ON l.invoice_no=h.invoice_no
                   JOIN batches b ON b.receipt_id=l.receipt_id JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN users u ON u.user_id=h.issued_by
                   WHERE substr(h.issued_at,1,10) BETWEEN ? AND ?
                   ORDER BY h.issued_at DESC, l.line_id""", (date_from, date_to))
            return [dict(row) for row in rows]

    def reports_returns(self, actor, date_from=None, date_to=None):
        self._require(actor, "pharmacist")
        date_from = date_from or (date.today() - timedelta(days=30)).isoformat()
        date_to = date_to or today()
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT r.recorded_at, d.brand_name, b.lot_number, r.quantity, r.item_condition,
                   r.outcome, r.reason, u.full_name AS recorder
                   FROM customer_returns r JOIN invoice_lines l ON l.line_id=r.line_id
                   JOIN batches b ON b.receipt_id=l.receipt_id JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN users u ON u.user_id=r.recorded_by
                   WHERE substr(r.recorded_at,1,10) BETWEEN ? AND ?
                   ORDER BY r.recorded_at DESC""", (date_from, date_to))
            return [dict(row) for row in rows]

    def reports_waste(self, actor, date_from=None, date_to=None):
        self._require(actor, "pharmacist")
        date_from = date_from or (date.today() - timedelta(days=30)).isoformat()
        date_to = date_to or today()
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT w.recorded_at, d.brand_name, b.lot_number, w.quantity, w.reason,
                   w.status, u.full_name AS submitter, m.full_name AS finalizer
                   FROM waste_records w JOIN batches b ON b.receipt_id=w.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id JOIN users u ON u.user_id=w.submitted_by
                   LEFT JOIN users m ON m.user_id=w.finalized_by
                   WHERE substr(w.recorded_at,1,10) BETWEEN ? AND ?
                   ORDER BY w.recorded_at DESC""", (date_from, date_to))
            return [dict(row) for row in rows]

    def audit_list(self, actor):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("سابقهٔ عملیات فقط برای مدیر است.")
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT e.occurred_at, u.full_name AS actor, e.operation_type, e.description,
                   e.quantity_delta, d.brand_name, b.lot_number
                   FROM audit_events e JOIN users u ON u.user_id=e.actor_id
                   LEFT JOIN drugs d ON d.drug_id=e.drug_id
                   LEFT JOIN batches b ON b.receipt_id=e.receipt_id
                   ORDER BY e.event_id DESC LIMIT 500""")
            return [dict(row) for row in rows]

    # ---- internal notices ---------------------------------------------------------

    def notices_send(self, actor, user_ids, body):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ارسال اعلان فقط در اختیار مدیر است.")
        body = text(body, "متن اعلان")
        if not isinstance(user_ids, list) or not user_ids:
            raise QanunError("حداقل یک گیرنده انتخاب کنید.")
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO notifications(sender_id,body,sent_at) VALUES (?,?,?)",
                (actor["user_id"], body, now_text()))
            notice_id = cursor.lastrowid
            for user_id in user_ids:
                user_id = whole(user_id, "گیرنده", 1)
                row = conn.execute("SELECT role FROM users WHERE user_id=?", (user_id,)).fetchone()
                if row is None or row["role"] == "patient":
                    raise QanunError("گیرنده باید یکی از کارکنان باشد.")
                conn.execute("INSERT INTO notification_recipients(notice_id,user_id) VALUES (?,?)",
                             (notice_id, user_id))
            audit(conn, actor, "notice_send", "ارسال اعلان داخلی")
            return notice_id

    def notices_inbox(self, actor):
        self._require(actor)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT n.notice_id, n.body, n.sent_at, u.full_name AS sender_name,
                   EXISTS(SELECT 1 FROM notification_replies r
                          WHERE r.notice_id=n.notice_id AND r.author_id=?) AS replied,
                   EXISTS(SELECT 1 FROM work_reports w
                          WHERE w.notice_id=n.notice_id AND w.author_id=?) AS reported
                   FROM notifications n JOIN notification_recipients m ON m.notice_id=n.notice_id
                   JOIN users u ON u.user_id=n.sender_id
                   WHERE m.user_id=? ORDER BY n.sent_at DESC""",
                (actor["user_id"], actor["user_id"], actor["user_id"]))
            return [dict(row) for row in rows]

    def notices_sent(self, actor):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("این فهرست فقط برای مدیر است.")
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT n.notice_id, n.body, n.sent_at,
                   (SELECT group_concat(u.full_name, '، ') FROM notification_recipients m
                    JOIN users u ON u.user_id=m.user_id WHERE m.notice_id=n.notice_id) AS recipients,
                   (SELECT COUNT(*) FROM notification_replies r WHERE r.notice_id=n.notice_id) AS replies,
                   (SELECT COUNT(*) FROM work_reports w WHERE w.notice_id=n.notice_id) AS reports
                   FROM notifications n WHERE n.sender_id=? ORDER BY n.sent_at DESC""",
                (actor["user_id"],))
            return [dict(row) for row in rows]

    def notices_detail(self, actor, notice_id):
        self._require(actor)
        notice_id = whole(notice_id, "شناسه اعلان", 1)
        with self.db.read() as conn:
            notice = conn.execute("SELECT * FROM notifications WHERE notice_id=?",
                                  (notice_id,)).fetchone()
            if notice is None:
                raise QanunError("اعلان پیدا نشد.")
            recipient = conn.execute(
                "SELECT 1 FROM notification_recipients WHERE notice_id=? AND user_id=?",
                (notice_id, actor["user_id"])).fetchone()
            if notice["sender_id"] != actor["user_id"] and recipient is None:
                raise PermissionDenied("این اعلان برای شما نیست.")
            replies = [dict(row) for row in conn.execute(
                """SELECT r.body, r.sent_at, u.full_name AS author FROM notification_replies r
                   JOIN users u ON u.user_id=r.author_id WHERE r.notice_id=? ORDER BY r.sent_at""",
                (notice_id,))]
            reports = [dict(row) for row in conn.execute(
                """SELECT w.body, w.submitted_at, u.full_name AS author FROM work_reports w
                   JOIN users u ON u.user_id=w.author_id WHERE w.notice_id=? ORDER BY w.submitted_at""",
                (notice_id,))]
            recipients = [dict(row) for row in conn.execute(
                """SELECT u.user_id, u.full_name FROM notification_recipients m
                   JOIN users u ON u.user_id=m.user_id WHERE m.notice_id=?""", (notice_id,))]
        return {"notice": dict(notice), "replies": replies, "reports": reports,
                "recipients": recipients}

    def notices_reply(self, actor, notice_id, body):
        self._require(actor)
        body = text(body, "متن پاسخ")
        with self.db.transaction() as conn:
            notice_id = whole(notice_id, "شناسه اعلان", 1)
            if conn.execute("SELECT 1 FROM notification_recipients WHERE notice_id=? AND user_id=?",
                            (notice_id, actor["user_id"])).fetchone() is None:
                raise PermissionDenied("شما گیرندهٔ این اعلان نیستید.")
            conn.execute(
                "INSERT INTO notification_replies(notice_id,author_id,body,sent_at) VALUES (?,?,?,?)",
                (notice_id, actor["user_id"], body, now_text()))
            audit(conn, actor, "notice_reply", "پاسخ به اعلان مدیر")

    def work_reports_submit(self, actor, notice_id, body):
        self._require(actor)
        body = text(body, "متن گزارش")
        with self.db.transaction() as conn:
            notice_id = whole(notice_id, "شناسه اعلان", 1)
            if conn.execute("SELECT 1 FROM notification_recipients WHERE notice_id=? AND user_id=?",
                            (notice_id, actor["user_id"])).fetchone() is None:
                raise PermissionDenied("شما گیرندهٔ این اعلان نیستید.")
            conn.execute(
                "INSERT INTO work_reports(notice_id,author_id,body,submitted_at) VALUES (?,?,?,?)",
                (notice_id, actor["user_id"], body, now_text()))
            audit(conn, actor, "work_report", "ارسال گزارش کاری به مدیر")

    # ---- backup -------------------------------------------------------------------

    def backup_export(self, actor):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("تهیهٔ نسخهٔ پشتیبان فقط در اختیار مدیر است.")
        data = self.db.backup_bytes()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return {"filename": f"qanun-{stamp}.sqlite3",
                "data": base64.b64encode(data).decode("ascii")}

    def backup_import(self, actor, data):
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("بازیابی اطلاعات فقط در اختیار مدیر است.")
        if not isinstance(data, str) or not data:
            raise QanunError("فایل پشتیبان انتخاب نشده است.")
        try:
            raw = base64.b64decode(data, validate=True)
        except (ValueError, TypeError):
            raise QanunError("فایل پشتیبان معتبر نیست.") from None
        self.db.restore_bytes(raw)
        return {"revision": self.db.revision()}

    # ---- demo ---------------------------------------------------------------------

    def seed_demo(self):
        created = seed_demo(self.db)
        if not created:
            return False
        with self.db.read() as conn:
            pharmacist = conn.execute("SELECT * FROM users WHERE username='pharmacist'").fetchone()
            drugs = {row["drug_code"]: row["drug_id"] for row in conn.execute(
                "SELECT drug_id, drug_code FROM drugs")}
            batches = {row["lot_number"]: row["receipt_id"] for row in conn.execute(
                "SELECT receipt_id, lot_number FROM batches")}
        actor = public_user(pharmacist)
        self.sales_commit(actor, [
            {"drug_id": drugs["DRG-001"], "quantity": 10},
            {"drug_id": drugs["DRG-003"], "quantity": 2, "prescription_no": "RX-1001"},
        ], national_id="0012345678")
        self.waste_request(actor, batches["LOT-C"], 1, "بستهٔ آسیب‌دیده در قفسه")
        return True
