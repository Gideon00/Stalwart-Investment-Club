-- =============================================================================
-- STALWART CLUB: INTEREST, DIVIDEND AND SUMMARY QUERIES (corrected)
--
-- Changes from the original file:
--   * Two views hold the logic that was copy-pasted into four places, so it
--     can't drift: v_live_loans and v_rollover_cycles.
--   * Loan status is worked out from the numbers (same 33-day rule as
--     resolve_loan_status in loans.py), not from the stored loans.status,
--     which goes stale until someone opens /loans.
--   * Syntax errors fixed (missing AND, missing semicolons).
--   * Completed-loan interest no longer uses (amount_paid - principal) for
--     loans that were rolled over, because rollover overwrites principal and
--     resets amount_paid.
--   * Cash at hand also subtracts withdrawals.
--   * The duplicate fee expression and the misleading principal column in
--     the summary are gone.
--
-- Interest is treated as paid first: a part-payment counts as interest until
-- that cycle's interest is covered. Confirm that matches club policy.
-- =============================================================================


-- =============================================================================
-- 0. ONE-OFF FIX (review before running, do NOT run blindly)
-- fees.is_refunded defaulted to TRUE, so every fee was stored as refunded.
-- Check which existing rows were really refunded before flipping them.
-- =============================================================================
-- ALTER TABLE fees ALTER COLUMN is_refunded SET DEFAULT FALSE;
-- ALTER TABLE fees ALTER COLUMN refund_date DROP DEFAULT;
-- UPDATE fees SET is_refunded = FALSE, refund_date = NULL WHERE <rows you know were never refunded>;


-- =============================================================================
-- 1. SHARED VIEWS (run once; CREATE OR REPLACE is safe to re-run)
-- If you add columns to loans later, re-run v_live_loans so it picks them up.
-- =============================================================================

-- Every loan with its true status today.
CREATE OR REPLACE VIEW v_live_loans AS
SELECT
    l.*,
    CASE
        WHEN l.total_repayable - l.amount_paid <= 0 THEN 'completed'
        WHEN CURRENT_DATE > l.due_date + 33         THEN 'defaulted'
        WHEN CURRENT_DATE > l.due_date              THEN 'overdue'
        ELSE 'active'
    END AS live_status
FROM loans l;

-- One row per CLOSED cycle (a cycle closes when the loan is rolled over),
-- with the interest that cycle owed.
--   roll 1: interest is backed out of (paid + rolled) at the loan's rate
--   roll n: interest is the new_interest set by roll n-1
CREATE OR REPLACE VIEW v_rollover_cycles AS
SELECT
    r.loan_id,
    r.roll_num,
    r.amount_paid,
    CASE
        WHEN r.roll_num = 1 THEN
            (r.amount_paid + r.amount_rolled)
            - ROUND((r.amount_paid + r.amount_rolled) / (1 + r.interest_rate / 100), 2)
        ELSE LAG(r.new_interest) OVER (PARTITION BY r.loan_id ORDER BY r.roll_num)
    END AS interest_due
FROM roll_over r;


-- =============================================================================
-- 2. BIRD'S-EYE VIEW OF THE LOAN BOOK, BY STATUS (current cycle only)
-- Rolled-over history is covered in sections 4 and 5.
-- =============================================================================
SELECT
    live_status AS status,
    COUNT(*) AS number_of_loans,
    COALESCE(SUM(interest_amount), 0) AS current_cycle_interest_charged,
    COALESCE(SUM(LEAST(amount_paid, interest_amount)), 0) AS current_cycle_interest_collected,
    COALESCE(SUM(GREATEST(amount_paid - total_repayable, 0)), 0) AS overpayments
FROM v_live_loans
GROUP BY live_status
ORDER BY live_status;


-- =============================================================================
-- 3. COMPLETED LOANS
-- =============================================================================

-- 3a. Completed, NEVER rolled over: interest including overpayments
SELECT COALESCE(SUM(amount_paid - principal), 0) AS total_interest_with_overpayments
FROM v_live_loans
WHERE live_status = 'completed'
  AND id NOT IN (SELECT loan_id FROM roll_over);

-- 3b. Completed, NEVER rolled over: interest excluding overpayments
-- (a completed loan has paid its full interest, so this is the charged amount)
SELECT COALESCE(SUM(interest_amount), 0) AS total_interest
FROM v_live_loans
WHERE live_status = 'completed'
  AND id NOT IN (SELECT loan_id FROM roll_over);

-- 3c. Completed loans that were rolled over at some point
SELECT
    l.*,
    (SELECT COUNT(*) FROM roll_over r WHERE r.loan_id = l.id) AS times_rolled_over
FROM v_live_loans l
WHERE l.live_status = 'completed'
  AND l.id IN (SELECT loan_id FROM roll_over)
ORDER BY l.id;

-- 3d. Completed loans, ALL cycles (closed cycles + the final one), excl. overpayments
SELECT
    COALESCE((SELECT SUM(interest_amount)
                FROM v_live_loans WHERE live_status = 'completed'), 0)
  + COALESCE((SELECT SUM(LEAST(c.amount_paid, c.interest_due))
                FROM v_rollover_cycles c
                JOIN v_live_loans l ON l.id = c.loan_id
               WHERE l.live_status = 'completed'), 0)
    AS total_interest_completed_loans;


-- =============================================================================
-- 4. OVERDUE AND DEFAULTED LOANS (current cycle)
-- =============================================================================
SELECT
    live_status AS status,
    COUNT(*) AS number_of_loans,
    COALESCE(SUM(LEAST(amount_paid, interest_amount)), 0) AS interest_collected,
    COALESCE(SUM(GREATEST(total_repayable - amount_paid, 0)), 0) AS balance_outstanding
FROM v_live_loans
WHERE live_status IN ('overdue', 'defaulted')
GROUP BY live_status
ORDER BY live_status;


-- =============================================================================
-- 5. ROLLED-OVER LOANS
-- =============================================================================

-- 5a. Cycle-by-cycle breakdown
SELECT
    loan_id,
    roll_num,
    amount_paid,
    interest_due,
    LEAST(amount_paid, interest_due) AS interest_collected
FROM v_rollover_cycles
ORDER BY loan_id, roll_num;

-- 5b. Bird's-eye total of interest collected in closed rollover cycles
SELECT COALESCE(SUM(LEAST(amount_paid, interest_due)), 0) AS total_rollover_interest_collected
FROM v_rollover_cycles;


-- =============================================================================
-- 6. MONEY STILL TO COME IN FROM LOANS
-- =============================================================================

-- 6a. Total
SELECT COALESCE(SUM(GREATEST(total_repayable - amount_paid, 0)), 0) AS incoming_funds FROM loans;
SELECT COALESCE(SUM(balance_remaining), 0) AS incoming_funds FROM loans

-- 6b. Per loan
SELECT
    l.id AS loan_id,
    b.full_name AS borrower,
    l.live_status AS status,
    l.due_date,
    GREATEST(l.total_repayable - l.amount_paid, 0) AS balance_remaining
FROM v_live_loans l
JOIN borrowers b ON b.id = l.borrower_id
WHERE l.live_status <> 'completed'
ORDER BY l.due_date;


-- =============================================================================
-- 7. DIVIDENDS
-- One query, both bases side by side. Pick the column the club votes for.
-- =============================================================================
WITH rollover_interest AS (
    SELECT COALESCE(SUM(LEAST(amount_paid, interest_due)), 0) AS total
    FROM v_rollover_cycles
),
current_interest AS (
    SELECT COALESCE(SUM(LEAST(amount_paid, interest_amount)), 0) AS total
    FROM loans
),
overpayments AS (
    SELECT COALESCE(SUM(amount_paid - total_repayable), 0) AS total
    FROM loans
    WHERE amount_paid > total_repayable
)
SELECT
    r.total                       AS rollover_interest_collected,
    c.total                       AS current_cycle_interest_collected,
    r.total + c.total             AS shareable_interest,
    o.total                       AS overpayments,
    r.total + c.total + o.total   AS shareable_interest_with_overpayments
FROM rollover_interest r
CROSS JOIN current_interest c
CROSS JOIN overpayments o;

-- 7b. Each member's pro-rata share (by total contributions) of the interest pool
WITH pool AS (
    SELECT
        (SELECT COALESCE(SUM(LEAST(amount_paid, interest_due)), 0) FROM v_rollover_cycles)
      + (SELECT COALESCE(SUM(LEAST(amount_paid, interest_amount)), 0) FROM loans)
        AS shareable_interest
),
totals AS (
    SELECT member_id, SUM(amount) AS contributed
    FROM contributions
    GROUP BY member_id
)
SELECT
    m.full_name,
    t.contributed,
    ROUND(t.contributed / SUM(t.contributed) OVER () * 100, 2) AS share_pct,
    ROUND(t.contributed / SUM(t.contributed) OVER () * p.shareable_interest, 2) AS dividend
FROM totals t
JOIN members m ON m.id = t.member_id
CROSS JOIN pool p
ORDER BY t.contributed DESC;


-- =============================================================================
-- 8. SUMMARY OF REPORT
-- =============================================================================
WITH contribution_summary AS (
    SELECT
        COALESCE(SUM(amount), 0) AS total_contributions,
        COUNT(*) AS contribution_count
    FROM contributions
),
fee_summary AS (
    SELECT
        COALESCE(SUM(amount), 0) AS fees_collected,
        COALESCE(SUM(amount) FILTER (WHERE is_refunded), 0) AS fees_refunded,
        -- Fees the club has paid and not been reimbursed for. This is the
        -- figure that reduces cash (the old net_fees and total_bank_charges
        -- were this same number twice).
        COALESCE(SUM(amount) FILTER (WHERE NOT is_refunded), 0) AS bank_charges
    FROM fees
),
loan_summary AS (
    SELECT
        COUNT(*) AS total_loans,
        COUNT(*) FILTER (WHERE live_status = 'active')    AS active_loans,
        COUNT(*) FILTER (WHERE live_status = 'completed') AS completed_loans,
        COUNT(*) FILTER (WHERE live_status = 'overdue')   AS overdue_loans,
        COUNT(*) FILTER (WHERE live_status = 'defaulted') AS defaulted_loans,
        COALESCE(SUM(GREATEST(total_repayable - amount_paid, 0)), 0) AS outstanding_balance
    FROM v_live_loans
),
transaction_summary AS (
    SELECT
        COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'repayment'), 0)           AS total_repayments_received,
        COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'loan_disbursement'), 0)   AS total_loan_disbursements,
        COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'borrowing'), 0)           AS total_borrowings,
        COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'borrowing_repayment'), 0) AS total_borrowing_repayments,
        COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'expense'), 0)             AS total_expenses,
        COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'withdrawal'), 0)          AS total_withdrawals
    FROM transactions
),
rollover_interest AS (
    SELECT COALESCE(SUM(LEAST(amount_paid, interest_due)), 0) AS total
    FROM v_rollover_cycles
),
current_interest AS (
    SELECT COALESCE(SUM(LEAST(amount_paid, interest_amount)), 0) AS total
    FROM loans
),
overpayment_summary AS (
    SELECT COALESCE(SUM(amount_paid - total_repayable), 0) AS total
    FROM loans
    WHERE amount_paid > total_repayable
)
SELECT
    -- CONTRIBUTIONS
    c.total_contributions,
    c.contribution_count,

    -- FEES
    f.fees_collected,
    f.fees_refunded,
    f.bank_charges,

    -- CASH POSITION
    c.total_contributions
      + t.total_repayments_received
      + t.total_borrowings
      - t.total_loan_disbursements
      - t.total_borrowing_repayments
      - t.total_expenses
      - t.total_withdrawals
      - f.bank_charges            AS cash_at_hand,

    -- LOAN PORTFOLIO
    l.total_loans,
    l.active_loans,
    l.completed_loans,
    l.overdue_loans,
    l.defaulted_loans,
    l.outstanding_balance,

    -- CASH MOVEMENT (all time)
    t.total_repayments_received,
    t.total_loan_disbursements,   -- true amount lent out (principal is overwritten on rollover)
    t.total_borrowings,
    t.total_borrowing_repayments,
    t.total_expenses,
    t.total_withdrawals,

    -- PROFIT / INTEREST
    ri.total                      AS rollover_interest_collected,
    ci.total                      AS current_cycle_interest_collected,
    ri.total + ci.total           AS total_interest_collected,
    o.total                       AS completed_loan_overpayments,
    ri.total + ci.total + o.total AS total_shareable_income
FROM contribution_summary c
CROSS JOIN fee_summary f
CROSS JOIN loan_summary l
CROSS JOIN transaction_summary t
CROSS JOIN rollover_interest ri
CROSS JOIN current_interest ci
CROSS JOIN overpayment_summary o;





-- =============================================================================
-- INSERT INTO TRANSACTIONS
-- ==============================================================================
-- Insert Repayment transaction
INSERT INTO transactions (
    transaction_type,
    amount,
    description,
    reference_id,
    reference_table,
    created_by
) VALUES (
    'repayment',
    3000.00,
    'Repayment of ₦3,000 interest by Iornyagh Martins on the missed contribution of August',
    68,          -- target id (or NULL if not tied to a single member)
    'contributions',
    1            -- admin/user members.id recording the transaction
);

-- Insert  Memeber expense transaction
INSERT INTO transactions (
    transaction_type,
    amount,
    description,
    reference_id,
    reference_table,
    created_by
) VALUES (
    'expense',
    5000.00,
    'Data allowance for member',
    5,          -- target id (or NULL if not tied to a single member)
    'members',
    1            -- admin/user id recording the transaction
);

-- Insert new member registration fee
INSERT INTO transactions (
    transaction_type,
    amount,
    description,
    reference_id,
    reference_table,
    created_by
) VALUES (
    'registration',
    5000.00,
    'Registration of ₦5,000 paid by Omaji Samuel for Joining Club',
    15,          -- target id (or NULL if not tied to a single member)
    'contributions',
    1            -- admin/user members.id recording the transaction
);
