-- Qanun pharmacy | Final phase | Relational design reference (SQLite 3.37+).
-- Run once on an empty database. Enable both connection PRAGMAs below on each connection.
-- Amounts are whole rials. Dates use YYYY-MM-DD, timestamps use pharmacy-local
-- YYYY-MM-DD HH:MM:SS. An intake row identifies one receipt, not a lot number.
-- The central application commits each business command, audit entries and one
-- revision together. On the LAN, clients call that service. Existing databases
-- are outside the scope of this design file.
--
-- Schema map
-- ----------
-- Identity/catalogue : users, storage_profiles, drugs, drug_substitutions
-- Warehouse          : storage_locations, location_profiles, batches
-- Sales/operations   : sales_invoices, invoice_lines, non_sale_exits,
--                      customer_returns, waste_records
-- Communication/audit: audit_events, notifications, notification_recipients,
--                      notification_replies, work_reports, store_state
-- Derived views      : compatible_shelves, batch_balances, invoice_totals,
--                      work_report_delivery, publication_issues
-- Guard triggers     : role, stock, expiry, price, privacy-adjacent facts,
--                      immutability, and monotone revision enforcement
--
-- Critical invariants enforced below:
-- * Stock is derived in batch_balances from receipts minus sales, exits,
--   finalized direct waste, plus restocked customer returns. Pending waste
--   requests deliberately do not reserve or deduct stock until approved.
-- * A receipt's historical fields are immutable; movements are separate rows.
-- * FEFO ordering is (expiry_date, received_at, receipt_id).
-- * Sale and return triggers re-check shelf/expiry/price rules at insert time.
PRAGMA foreign_keys = ON;
PRAGMA recursive_triggers = ON;
BEGIN;

-- Users: staff authenticate with username/password; patients are identified
-- by a ten-digit national ID and deliberately have no password hash.
CREATE TABLE users (
    user_id       INTEGER PRIMARY KEY,
    role          TEXT NOT NULL CHECK (role IN ('manager','pharmacist','warehouseKeeper','patient')),
    full_name     TEXT,
    username      TEXT UNIQUE,
    password_hash TEXT,
    national_id   TEXT UNIQUE,
    is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    auth_version  INTEGER NOT NULL DEFAULT 0 CHECK (auth_version >= 0),
    CHECK (
        (role = 'patient' AND national_id IS NOT NULL AND length(national_id) = 10
         AND national_id NOT GLOB '*[^0-9]*' AND username IS NULL AND password_hash IS NULL)
        OR
        (role <> 'patient' AND national_id IS NULL AND username IS NOT NULL
         AND length(trim(username)) > 0 AND password_hash IS NOT NULL AND length(password_hash) > 0)
    )
) STRICT;

-- One administrator per local database. The service layer validates this
-- rule too, but the partial unique index is the final race-safe guard.
CREATE UNIQUE INDEX one_manager_per_system ON users(role) WHERE role='manager';

-- Storage profiles describe temperature/environment requirements for drugs.
CREATE TABLE storage_profiles (
    profile_id INTEGER PRIMARY KEY,
    conditions TEXT NOT NULL UNIQUE CHECK (length(trim(conditions)) > 0)
) STRICT;

-- Drug catalogue: one row per sellable product, with pricing and stock policy.
-- official_price = NULL means the drug exists but cannot be sold yet.
CREATE TABLE drugs (
    drug_id            INTEGER PRIMARY KEY,
    drug_code          TEXT NOT NULL UNIQUE CHECK (length(trim(drug_code)) > 0),
    barcode            TEXT NOT NULL UNIQUE CHECK (length(trim(barcode)) > 0),
    brand_name         TEXT NOT NULL,
    generic_name       TEXT NOT NULL,
    manufacturer       TEXT NOT NULL,
    dose               TEXT NOT NULL,
    form               TEXT NOT NULL,
    category           TEXT NOT NULL CHECK (category IN ('OTC','prescription','controlled')),
    storage_profile_id INTEGER NOT NULL REFERENCES storage_profiles(profile_id),
    official_price     INTEGER CHECK (official_price >= 0),
    min_stock          INTEGER NOT NULL DEFAULT 0 CHECK (min_stock >= 0),
    max_purchase_qty   INTEGER CHECK (max_purchase_qty > 0),
    is_active          INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1))
) STRICT;

-- Substitution links are unordered pairs; direction controls visibility.
CREATE TABLE drug_substitutions (
    original_drug_id    INTEGER NOT NULL REFERENCES drugs(drug_id),
    alternative_drug_id INTEGER NOT NULL REFERENCES drugs(drug_id),
    direction           TEXT NOT NULL CHECK (direction IN ('oneWay','twoWay')),
    PRIMARY KEY (original_drug_id, alternative_drug_id),
    CHECK (original_drug_id <> alternative_drug_id)
) STRICT;
-- A pair has one direction setting. Swap the endpoints to reverse a one-way link.
CREATE UNIQUE INDEX substitution_unordered_pair ON drug_substitutions (
    min(original_drug_id,alternative_drug_id), max(original_drug_id,alternative_drug_id)
);

-- Physical warehouse hierarchy: warehouse -> section -> shelf.
CREATE TABLE storage_locations (
    location_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
    kind        TEXT NOT NULL CHECK (kind IN ('warehouse','section','shelf')),
    description TEXT NOT NULL DEFAULT ''
) STRICT;

-- A shelf may accept one or more storage profiles (compatible drugs).
CREATE TABLE location_profiles (
    location_id INTEGER NOT NULL REFERENCES storage_locations(location_id),
    profile_id  INTEGER NOT NULL REFERENCES storage_profiles(profile_id),
    PRIMARY KEY (location_id,profile_id)
) STRICT;

-- Batches (receipts): the immutable intake fact. Remaining quantity is
-- computed by batch_balances so every movement stays separately auditable.
CREATE TABLE batches (
    receipt_id    INTEGER PRIMARY KEY,
    drug_id       INTEGER NOT NULL REFERENCES drugs(drug_id),
    shelf_id      INTEGER NOT NULL REFERENCES storage_locations(location_id),
    received_by   INTEGER NOT NULL REFERENCES users(user_id),
    lot_number    TEXT NOT NULL CHECK (length(trim(lot_number)) > 0),
    received_at   TEXT NOT NULL CHECK (datetime(received_at,'+0 seconds') IS received_at),
    expiry_date   TEXT NOT NULL CHECK (date(expiry_date,'+0 days') IS expiry_date),
    received_qty  INTEGER NOT NULL CHECK (received_qty > 0),
    purchase_price INTEGER NOT NULL CHECK (purchase_price >= 0),
    supplier_name TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','blocked')),
    CHECK (expiry_date >= substr(received_at,1,10))
) STRICT;
CREATE INDEX batches_fefo ON batches(drug_id,expiry_date,received_at,receipt_id);

-- Sales headers and lines. The header groups one atomic sale transaction.
CREATE TABLE sales_invoices (
    invoice_no TEXT PRIMARY KEY CHECK (length(trim(invoice_no)) > 0),
    issued_at  TEXT NOT NULL CHECK (datetime(issued_at,'+0 seconds') IS issued_at),
    issued_by  INTEGER NOT NULL REFERENCES users(user_id),
    patient_id INTEGER REFERENCES users(user_id)
) STRICT;

-- Sold lines snapshot the lot and shelf at sale time plus approved unit price.
CREATE TABLE invoice_lines (
    line_id          INTEGER PRIMARY KEY,
    invoice_no       TEXT NOT NULL REFERENCES sales_invoices(invoice_no),
    receipt_id       INTEGER NOT NULL REFERENCES batches(receipt_id),
    shelf_at_sale_id INTEGER NOT NULL REFERENCES storage_locations(location_id),
    quantity         INTEGER NOT NULL CHECK (quantity > 0),
    unit_sale_price  INTEGER NOT NULL CHECK (unit_sale_price >= 0),
    prescription_no  TEXT,
    selection_mode   TEXT NOT NULL CHECK (selection_mode IN ('FEFO','manual'))
) STRICT;
CREATE INDEX lines_by_batch ON invoice_lines(receipt_id);
CREATE INDEX lines_by_invoice ON invoice_lines(invoice_no);

-- Ordinary non-sale withdrawals (internal use, transfer, etc.). Waste has
-- its own workflow and is rejected by the service on this path.
CREATE TABLE non_sale_exits (
    exit_id        INTEGER PRIMARY KEY,
    receipt_id     INTEGER NOT NULL REFERENCES batches(receipt_id),
    recorded_by    INTEGER NOT NULL REFERENCES users(user_id),
    exit_type      TEXT NOT NULL CHECK (length(trim(exit_type)) > 0),
    quantity       INTEGER NOT NULL CHECK (quantity > 0),
    reason         TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    recorded_at    TEXT NOT NULL CHECK (datetime(recorded_at,'+0 seconds') IS recorded_at),
    selection_mode TEXT NOT NULL CHECK (selection_mode IN ('FEFO','manual'))
) STRICT;
CREATE INDEX exits_by_batch ON non_sale_exits(receipt_id);

-- Customer returns reference the original sale line. Outcome is restock for
-- sound, unexpired items; damaged or expired items become waste.
CREATE TABLE customer_returns (
    return_id     INTEGER PRIMARY KEY,
    line_id       INTEGER NOT NULL REFERENCES invoice_lines(line_id),
    recorded_by   INTEGER NOT NULL REFERENCES users(user_id),
    quantity      INTEGER NOT NULL CHECK (quantity > 0),
    item_condition TEXT NOT NULL CHECK (item_condition IN ('sound','damaged')),
    outcome       TEXT NOT NULL CHECK (outcome IN ('restock','waste')),
    recorded_at   TEXT NOT NULL CHECK (datetime(recorded_at,'+0 seconds') IS recorded_at),
    reason        TEXT
) STRICT;
CREATE INDEX returns_by_line ON customer_returns(line_id);

-- Waste workflow: pharmacists submit pending requests; managers finalize
-- them or post direct final waste. Pending rows do not affect stock yet.
CREATE TABLE waste_records (
    waste_id         INTEGER PRIMARY KEY,
    receipt_id       INTEGER NOT NULL REFERENCES batches(receipt_id),
    source_return_id INTEGER UNIQUE REFERENCES customer_returns(return_id),
    submitted_by     INTEGER NOT NULL REFERENCES users(user_id),
    finalized_by     INTEGER REFERENCES users(user_id),
    quantity         INTEGER NOT NULL CHECK (quantity > 0),
    reason           TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    status           TEXT NOT NULL CHECK (status IN ('pending','final')),
    recorded_at      TEXT NOT NULL CHECK (datetime(recorded_at,'+0 seconds') IS recorded_at),
    finalized_at     TEXT CHECK (finalized_at IS NULL OR datetime(finalized_at,'+0 seconds') IS finalized_at),
    CHECK ((status = 'pending' AND finalized_by IS NULL AND finalized_at IS NULL) OR
           (status = 'final' AND finalized_by IS NOT NULL AND finalized_at IS NOT NULL AND finalized_at >= recorded_at))
) STRICT;
CREATE INDEX waste_by_batch ON waste_records(receipt_id);

-- Append-only audit trail for authentication, admin, stock, and money
-- movements. quantity_delta always references a batch receipt.
CREATE TABLE audit_events (
    event_id       INTEGER PRIMARY KEY,
    actor_id       INTEGER NOT NULL REFERENCES users(user_id),
    receipt_id     INTEGER REFERENCES batches(receipt_id),
    drug_id        INTEGER REFERENCES drugs(drug_id),
    occurred_at    TEXT NOT NULL CHECK (datetime(occurred_at,'+0 seconds') IS occurred_at),
    operation_type TEXT NOT NULL,
    description    TEXT NOT NULL,
    quantity_delta INTEGER,
    CHECK (quantity_delta IS NULL OR receipt_id IS NOT NULL)
) STRICT;

-- Internal manager-to-staff notices and their recipient-scoped thread.
CREATE TABLE notifications (
    notice_id INTEGER PRIMARY KEY,
    sender_id INTEGER NOT NULL REFERENCES users(user_id),
    body      TEXT NOT NULL CHECK (length(trim(body)) > 0),
    sent_at   TEXT NOT NULL CHECK (datetime(sent_at,'+0 seconds') IS sent_at)
) STRICT;

-- Recipient membership: controls read access, replies, and work reports.
CREATE TABLE notification_recipients (
    notice_id INTEGER NOT NULL REFERENCES notifications(notice_id),
    user_id   INTEGER NOT NULL REFERENCES users(user_id),
    PRIMARY KEY (notice_id,user_id)
) STRICT;

-- Replies can only be written by a listed recipient.
CREATE TABLE notification_replies (
    reply_id  INTEGER PRIMARY KEY,
    notice_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    body      TEXT NOT NULL CHECK (length(trim(body)) > 0),
    sent_at   TEXT NOT NULL CHECK (datetime(sent_at,'+0 seconds') IS sent_at),
    FOREIGN KEY (notice_id,author_id) REFERENCES notification_recipients(notice_id,user_id)
) STRICT;

-- Work reports submitted by a recipient in response to a notice.
CREATE TABLE work_reports (
    report_id    INTEGER PRIMARY KEY,
    notice_id    INTEGER NOT NULL,
    author_id    INTEGER NOT NULL,
    body         TEXT NOT NULL CHECK (length(trim(body)) > 0),
    submitted_at TEXT NOT NULL CHECK (datetime(submitted_at,'+0 seconds') IS submitted_at),
    FOREIGN KEY (notice_id,author_id) REFERENCES notification_recipients(notice_id,user_id)
) STRICT;

-- Single-row shared revision. Every outermost transaction increments it,
-- allowing desktop clients to cheaply discover that data changed.
CREATE TABLE store_state (
    state_id INTEGER PRIMARY KEY CHECK (state_id = 1),
    revision INTEGER NOT NULL CHECK (revision >= 0)
) STRICT;
INSERT INTO store_state(state_id,revision) VALUES (1,0);

-- Stable public identity for LAN discovery and client confirmation. The
-- server owns this row; clients only read it through /health and discovery.
CREATE TABLE server_meta (
    server_id    TEXT PRIMARY KEY CHECK (length(trim(server_id)) > 0),
    display_name TEXT NOT NULL CHECK (length(trim(display_name)) > 0),
    created_at   TEXT NOT NULL CHECK (datetime(created_at,'+0 seconds') IS created_at)
) STRICT;

-- One-time notices generated by infrastructure migrations. They are separate
-- from business notifications so migration metadata never appears as a user
-- message in the staff inbox.
CREATE TABLE admin_notices (
    notice_id       INTEGER PRIMARY KEY,
    body            TEXT NOT NULL CHECK (length(trim(body)) > 0),
    created_at      TEXT NOT NULL CHECK (datetime(created_at,'+0 seconds') IS created_at),
    acknowledged_at TEXT CHECK (acknowledged_at IS NULL OR datetime(acknowledged_at,'+0 seconds') IS acknowledged_at)
) STRICT;

-- VIEWS -------------------------------------------------------------------
-- Compatibility lookup: shelf locations whose profile matches the drug.
CREATE VIEW compatible_shelves AS
SELECT d.drug_id, l.location_id AS shelf_id
FROM drugs AS d
JOIN location_profiles AS p ON p.profile_id = d.storage_profile_id
JOIN storage_locations AS l ON l.location_id = p.location_id AND l.kind = 'shelf';

-- On-hand quantity per receipt. Aggregates are separate subqueries to avoid
-- row multiplication when a batch has many movements. Audit rows are not a
-- stock source; only business movement tables are counted.
CREATE VIEW batch_balances AS
SELECT b.receipt_id, b.received_qty
    - COALESCE((SELECT SUM(quantity) FROM invoice_lines WHERE receipt_id=b.receipt_id),0)
    - COALESCE((SELECT SUM(quantity) FROM non_sale_exits WHERE receipt_id=b.receipt_id),0)
    - COALESCE((SELECT SUM(quantity) FROM waste_records WHERE receipt_id=b.receipt_id
                AND status='final' AND source_return_id IS NULL),0)
    + COALESCE((SELECT SUM(r.quantity) FROM customer_returns AS r
                JOIN invoice_lines AS l ON l.line_id=r.line_id
                WHERE l.receipt_id=b.receipt_id AND r.outcome='restock'),0) AS physical_qty
FROM batches AS b;

-- Convenience total used for reporting and consistency checks.
CREATE VIEW invoice_totals AS
SELECT h.invoice_no, COALESCE(SUM(l.quantity*l.unit_sale_price),0) AS total_rials
FROM sales_invoices AS h LEFT JOIN invoice_lines AS l ON h.invoice_no=l.invoice_no
GROUP BY h.invoice_no;

-- Joins each work report to the sender who should receive it.
CREATE VIEW work_report_delivery AS
SELECT r.report_id,r.notice_id,r.author_id,n.sender_id AS recipient_id,r.body,r.submitted_at
FROM work_reports AS r JOIN notifications AS n ON n.notice_id=r.notice_id;

-- Required child sets are meaningful at publication, after all rows exist.
-- The service must roll back if this view returns any row before COMMIT.
-- Consistency checks intended to return zero rows before a transaction commits.
CREATE VIEW publication_issues AS
SELECT 'invoice_without_line' AS rule, h.invoice_no AS record_key
FROM sales_invoices AS h WHERE NOT EXISTS (SELECT 1 FROM invoice_lines AS l WHERE l.invoice_no=h.invoice_no)
UNION ALL
SELECT 'notice_without_recipient', CAST(n.notice_id AS TEXT)
FROM notifications AS n WHERE NOT EXISTS (SELECT 1 FROM notification_recipients AS m WHERE m.notice_id=n.notice_id)
UNION ALL
SELECT 'return_without_waste', CAST(r.return_id AS TEXT)
FROM customer_returns AS r WHERE r.outcome='waste' AND NOT EXISTS
    (SELECT 1 FROM waste_records AS w WHERE w.source_return_id=r.return_id);

-- The authenticated service supplies actors, controls catalogue/price writes,
-- allocates FEFO or an explicit manual receipt, and restricts patient queries.
-- Final publication is one transaction: at least one line per issued invoice,
-- at least one staff recipient per sent notice, one waste record per non-restock
-- return, matching audit entries, and one increment of store_state.revision.

-- TRIGGERS ----------------------------------------------------------------
-- The database is a second line of defense: even if a caller bypasses the
-- service layer, these guards reject role, compatibility, expiry, stock, and
-- workflow violations. Service-level errors use Persian messages; these SQL
-- messages are diagnostic invariants.
CREATE TRIGGER batch_intake_guard BEFORE INSERT ON batches
BEGIN
    SELECT RAISE(ABORT,'Select one compatible shelf')
    WHERE NOT EXISTS (SELECT 1 FROM compatible_shelves WHERE drug_id=NEW.drug_id AND shelf_id=NEW.shelf_id);
    SELECT RAISE(ABORT,'Intake requires a warehouse keeper or manager')
    WHERE (SELECT role FROM users WHERE user_id=NEW.received_by)
          NOT IN ('warehouseKeeper','manager');
END;

CREATE TRIGGER batch_move_guard BEFORE UPDATE OF shelf_id ON batches
BEGIN
    SELECT RAISE(ABORT,'Select one compatible shelf')
    WHERE NOT EXISTS (SELECT 1 FROM compatible_shelves WHERE drug_id=NEW.drug_id AND shelf_id=NEW.shelf_id);
END;

CREATE TRIGGER drug_profile_guard BEFORE UPDATE OF storage_profile_id ON drugs
BEGIN
    SELECT RAISE(ABORT,'Move affected receipts before changing the required profile')
    WHERE EXISTS (SELECT 1 FROM batches AS b WHERE b.drug_id=OLD.drug_id AND NOT EXISTS
                  (SELECT 1 FROM location_profiles WHERE location_id=b.shelf_id AND profile_id=NEW.storage_profile_id));
END;

CREATE TRIGGER location_kind_guard BEFORE UPDATE OF kind ON storage_locations
WHEN NEW.kind <> 'shelf'
BEGIN
    SELECT RAISE(ABORT,'Current receipts require a shelf')
    WHERE EXISTS (SELECT 1 FROM batches WHERE shelf_id=OLD.location_id);
END;

CREATE TRIGGER location_profile_delete_guard BEFORE DELETE ON location_profiles
BEGIN
    SELECT RAISE(ABORT,'The shelf profile is in use')
    WHERE EXISTS (SELECT 1 FROM batches AS b JOIN drugs AS d ON d.drug_id=b.drug_id
                  WHERE b.shelf_id=OLD.location_id AND d.storage_profile_id=OLD.profile_id);
END;

CREATE TRIGGER location_profile_update_guard BEFORE UPDATE ON location_profiles
WHEN NEW.location_id <> OLD.location_id OR NEW.profile_id <> OLD.profile_id
BEGIN
    SELECT RAISE(ABORT,'The shelf profile is in use')
    WHERE EXISTS (SELECT 1 FROM batches AS b JOIN drugs AS d ON d.drug_id=b.drug_id
                  WHERE b.shelf_id=OLD.location_id AND d.storage_profile_id=OLD.profile_id);
END;

-- Sales guards: issuer must be pharmacist/manager, patient link must point to
-- a patient, and each line must match an active, unexpired, priced receipt.
CREATE TRIGGER invoice_actors_guard BEFORE INSERT ON sales_invoices
BEGIN
    SELECT RAISE(ABORT,'The invoice issuer must have the sales role')
    WHERE (SELECT role FROM users WHERE user_id=NEW.issued_by) NOT IN ('pharmacist','manager');
    SELECT RAISE(ABORT,'The linked account must be a patient')
    WHERE NEW.patient_id IS NOT NULL AND (SELECT role FROM users WHERE user_id=NEW.patient_id) <> 'patient';
END;

CREATE TRIGGER sale_line_guard BEFORE INSERT ON invoice_lines
BEGIN
    SELECT RAISE(ABORT,'Receipt, shelf, approved price or prescription is invalid')
    WHERE NOT EXISTS (
        SELECT 1 FROM batches AS b JOIN drugs AS d ON d.drug_id=b.drug_id
        JOIN sales_invoices AS h ON h.invoice_no=NEW.invoice_no
        WHERE b.receipt_id=NEW.receipt_id AND b.status='active' AND d.is_active=1
          AND b.received_at <= h.issued_at AND b.expiry_date >= substr(h.issued_at,1,10)
          AND b.shelf_id=NEW.shelf_at_sale_id AND NEW.unit_sale_price=d.official_price
          AND (d.category='OTC' OR length(trim(COALESCE(NEW.prescription_no,'')))>0)
    );
    SELECT RAISE(ABORT,'Insufficient receipt balance')
    WHERE NEW.quantity > (SELECT physical_qty FROM batch_balances WHERE receipt_id=NEW.receipt_id);
    SELECT RAISE(ABORT,'Purchase cap exceeded across this invoice')
    FROM batches AS b JOIN drugs AS d ON d.drug_id=b.drug_id
    WHERE b.receipt_id=NEW.receipt_id AND NEW.quantity + COALESCE((
        SELECT SUM(l.quantity) FROM invoice_lines AS l JOIN batches AS x ON x.receipt_id=l.receipt_id
        WHERE l.invoice_no=NEW.invoice_no AND x.drug_id=b.drug_id),0) > d.max_purchase_qty;
END;

-- Warehouse withdrawal guard: only active, unexpired stock with a balance may
-- leave through the non-sale path, and only a warehouse keeper may record it.
CREATE TRIGGER non_sale_exit_guard BEFORE INSERT ON non_sale_exits
BEGIN
    SELECT RAISE(ABORT,'Ordinary withdrawal requires a warehouse keeper and eligible stock')
    WHERE NOT EXISTS (SELECT 1 FROM batches AS b JOIN drugs AS d ON d.drug_id=b.drug_id
        JOIN batch_balances AS s ON s.receipt_id=b.receipt_id
        JOIN users AS u ON u.user_id=NEW.recorded_by
        WHERE b.receipt_id=NEW.receipt_id AND u.role='warehouseKeeper' AND b.status='active'
          AND d.is_active=1 AND b.received_at<=NEW.recorded_at AND b.expiry_date>=substr(NEW.recorded_at,1,10)
          AND s.physical_qty>=NEW.quantity);
END;

CREATE TRIGGER customer_return_guard BEFORE INSERT ON customer_returns
BEGIN
    SELECT RAISE(ABORT,'Return exceeds the remaining sold quantity or has an invalid outcome')
    WHERE NOT EXISTS (SELECT 1 FROM invoice_lines AS l JOIN batches AS b ON b.receipt_id=l.receipt_id
        JOIN sales_invoices AS i ON i.invoice_no=l.invoice_no JOIN users AS u ON u.user_id=NEW.recorded_by
        WHERE l.line_id=NEW.line_id AND u.role IN ('manager','pharmacist') AND i.issued_at<=NEW.recorded_at
          AND NEW.quantity <= l.quantity-COALESCE((SELECT SUM(quantity) FROM customer_returns WHERE line_id=l.line_id),0)
          AND NEW.outcome=CASE WHEN NEW.item_condition='sound' AND b.expiry_date>=substr(NEW.recorded_at,1,10)
                               THEN 'restock' ELSE 'waste' END);
END;

CREATE TRIGGER waste_creation_guard BEFORE INSERT ON waste_records
BEGIN
    SELECT RAISE(ABORT,'A pharmacist submits pending waste; a manager posts direct final waste')
    WHERE NOT EXISTS (SELECT 1 FROM users AS u WHERE u.user_id=NEW.submitted_by AND
        ((NEW.status='pending' AND u.role='pharmacist') OR
         (NEW.status='final' AND u.role='manager' AND NEW.finalized_by=NEW.submitted_by)));
    SELECT RAISE(ABORT,'Returned waste must match the return and original receipt')
    WHERE NEW.source_return_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM customer_returns AS r JOIN invoice_lines AS l ON r.line_id=l.line_id
        WHERE r.return_id=NEW.source_return_id AND r.outcome='waste' AND l.receipt_id=NEW.receipt_id
          AND r.quantity=NEW.quantity AND r.recorded_at<=NEW.recorded_at);
    SELECT RAISE(ABORT,'Waste predates intake')
    WHERE NEW.recorded_at < (SELECT received_at FROM batches WHERE receipt_id=NEW.receipt_id);
    SELECT RAISE(ABORT,'Insufficient stock for finalized shelf waste')
    WHERE NEW.status='final' AND NEW.source_return_id IS NULL AND
          NEW.quantity > (SELECT physical_qty FROM batch_balances WHERE receipt_id=NEW.receipt_id);
END;

CREATE TRIGGER waste_approval_guard BEFORE UPDATE ON waste_records
BEGIN
    SELECT RAISE(ABORT,'Only one manager approval of an existing pending request is allowed')
    WHERE OLD.status <> 'pending' OR NEW.status <> 'final'
       OR NEW.waste_id IS NOT OLD.waste_id OR NEW.receipt_id IS NOT OLD.receipt_id
       OR NEW.source_return_id IS NOT OLD.source_return_id OR NEW.submitted_by IS NOT OLD.submitted_by
       OR NEW.quantity IS NOT OLD.quantity OR NEW.reason IS NOT OLD.reason OR NEW.recorded_at IS NOT OLD.recorded_at
       OR NOT EXISTS (SELECT 1 FROM users WHERE user_id=NEW.finalized_by AND role='manager');
    SELECT RAISE(ABORT,'Insufficient stock for finalized shelf waste')
    WHERE NEW.source_return_id IS NULL AND
          NEW.quantity > (SELECT physical_qty FROM batch_balances WHERE receipt_id=NEW.receipt_id);
END;

-- Internal communication guards: managers send, staff receive, and only
-- listed recipients can reply or report.
CREATE TRIGGER notice_sender_guard BEFORE INSERT ON notifications
BEGIN
    SELECT RAISE(ABORT,'Only a manager can send an internal notice')
    WHERE NOT EXISTS (SELECT 1 FROM users WHERE user_id=NEW.sender_id AND role='manager');
END;

CREATE TRIGGER notice_member_guard BEFORE INSERT ON notification_recipients
BEGIN
    SELECT RAISE(ABORT,'Internal notice recipients must be staff')
    WHERE NOT EXISTS (SELECT 1 FROM users WHERE user_id=NEW.user_id AND role<>'patient');
END;

CREATE TRIGGER reply_author_guard BEFORE INSERT ON notification_replies
BEGIN
    SELECT RAISE(ABORT,'An active staff role and a previously sent notice are required')
    WHERE NOT EXISTS (SELECT 1 FROM users AS u JOIN notifications AS n ON n.notice_id=NEW.notice_id
                      WHERE u.user_id=NEW.author_id AND u.role<>'patient' AND n.sent_at<=NEW.sent_at);
END;

CREATE TRIGGER report_author_guard BEFORE INSERT ON work_reports
BEGIN
    SELECT RAISE(ABORT,'An active staff role and a previously sent notice are required')
    WHERE NOT EXISTS (SELECT 1 FROM users AS u JOIN notifications AS n ON n.notice_id=NEW.notice_id
                      WHERE u.user_id=NEW.author_id AND u.role<>'patient' AND n.sent_at<=NEW.submitted_at);
END;

-- Immutability and monotonic revision guards. Historical facts are retained
-- forever; corrections must be expressed as new movements, not edits/deletes.
-- Posted facts retain historical quantities, prices, actors and shelf snapshots.
CREATE TRIGGER batch_facts_immutable
BEFORE UPDATE OF receipt_id,drug_id,received_by,lot_number,received_at,expiry_date,received_qty,purchase_price,supplier_name ON batches
BEGIN SELECT RAISE(ABORT,'Intake facts are immutable'); END;
CREATE TRIGGER batches_no_delete BEFORE DELETE ON batches
BEGIN SELECT RAISE(ABORT,'Preserve the receipt history'); END;
CREATE TRIGGER drugs_no_delete BEFORE DELETE ON drugs
BEGIN SELECT RAISE(ABORT,'Deactivate a catalogue item with is_active'); END;
CREATE TRIGGER waste_no_delete BEFORE DELETE ON waste_records
BEGIN SELECT RAISE(ABORT,'Preserve the original waste record'); END;
CREATE TRIGGER store_state_no_delete BEFORE DELETE ON store_state
BEGIN SELECT RAISE(ABORT,'Preserve the live revision'); END;
CREATE TRIGGER store_state_monotone BEFORE UPDATE OF revision ON store_state WHEN NEW.revision<=OLD.revision
BEGIN SELECT RAISE(ABORT,'Shared revision must advance'); END;

CREATE TRIGGER sales_invoices_no_update BEFORE UPDATE ON sales_invoices
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER sales_invoices_no_delete BEFORE DELETE ON sales_invoices
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER invoice_lines_no_update BEFORE UPDATE ON invoice_lines
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER invoice_lines_no_delete BEFORE DELETE ON invoice_lines
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER non_sale_exits_no_update BEFORE UPDATE ON non_sale_exits
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER non_sale_exits_no_delete BEFORE DELETE ON non_sale_exits
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER customer_returns_no_update BEFORE UPDATE ON customer_returns
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER customer_returns_no_delete BEFORE DELETE ON customer_returns
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER notifications_no_update BEFORE UPDATE ON notifications
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER notifications_no_delete BEFORE DELETE ON notifications
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER notification_recipients_no_update BEFORE UPDATE ON notification_recipients
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER notification_recipients_no_delete BEFORE DELETE ON notification_recipients
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER notification_replies_no_update BEFORE UPDATE ON notification_replies
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER notification_replies_no_delete BEFORE DELETE ON notification_replies
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER work_reports_no_update BEFORE UPDATE ON work_reports
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;
CREATE TRIGGER work_reports_no_delete BEFORE DELETE ON work_reports
BEGIN SELECT RAISE(ABORT,'Posted history is immutable'); END;

-- All schema objects are created atomically when applied to a new database.
COMMIT;
