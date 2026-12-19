-- =================================================================================
-- INTEREST CALCULATION 
-- Birds Eye view of all interest including loans with rolled over history
-- =================================================================================
SELECT
    status,

    COUNT(*) AS number_of_loans,

    COALESCE(SUM(interest_amount), 0)
        AS interest_generated,

    COALESCE(SUM(
        CASE
            WHEN amount_paid > 0 THEN interest_amount
            ELSE 0
        END
    ), 0) AS interest_from_loans_with_payments,

    COALESCE(SUM(
        CASE
            WHEN status = 'completed'
                 AND amount_paid > total_repayable
            THEN amount_paid - total_repayable
            ELSE 0
        END
    ), 0) AS overpayments

FROM loans GROUP BY status ORDER BY status;

-- ===========================================================
-- Individual contribution
-- ===========================================================
SELECT
    m.id,
    m.full_name,
    COALESCE(SUM(c.amount), 0) AS total_contributions,
    COUNT(c.id) AS contribution_count
FROM members m
LEFT JOIN contributions c
    ON c.member_id = m.id
GROUP BY
    m.id,
    m.full_name
ORDER BY
    total_contributions DESC;

-- ===================================================================================
-- INTEREST CALCULATION
-- Completed loans only
-- ===================================================================================

-- Sum of Interest in completed loans including Overpayments
SELECT
    COALESCE(SUM(amount_paid - principal), 0) AS total_interest
FROM loans
WHERE status = 'completed';
 
-- Interest from loans never rolled over: interest including overpayments
SELECT
    COALESCE(SUM(amount_paid - principal), 0) AS total_interest_generated
FROM loans
WHERE status = 'completed' AND id NOT IN (
    SELECT loan_id
    FROM roll_over
);
-- See completed loans that were rolled over in the past
SELECT * FROM loans WHERE id IN (SELECT loan_id FROM roll_over) AND status = 'completed'


-- Sum of Interest in completed loans excluding overpayments
SELECT
    COALESCE(SUM(interest_amount), 0) AS total_interest
FROM loans
WHERE amount_paid > 0
AND status = 'completed';


-- ====================================================================================
-- INTEREST CALCULATION
-- Overdue and Defaulted loans only
-- ====================================================================================

SELECT
    status,
    COUNT(*) AS number_of_loans,
    COALESCE(
        SUM(
            LEAST(amount_paid, interest_amount)
        ), 0
    ) AS interest_collected
FROM loans
WHERE status IN ('overdue', 'defaulted')
-- AND amount_paid > 0
-- AND id NOT IN (
--     SELECT loan_id
--     FROM roll_over
-- )
GROUP BY status
ORDER BY status;

--  ====================================================================================
-- INTEREST CALCULATION
-- roll over loans only
-- ====================================================================================
-- Individual breakdown
WITH rollover_history AS (
    SELECT
        loan_id,
        roll_num,
        amount_paid,
        amount_rolled,
        interest_rate,

        LAG(new_interest) OVER (
            PARTITION BY loan_id
            ORDER BY roll_num
        ) AS previous_interest

    FROM roll_over
),

cycle_interest AS (
    SELECT
        loan_id,
        roll_num,
        amount_paid,

        CASE
            WHEN roll_num = 1 THEN
                (amount_paid + amount_rolled)
                -
                ROUND(
                    (amount_paid + amount_rolled)
                    / (1 + interest_rate / 100),
                    2
                )
            ELSE previous_interest
        END AS interest_due

    FROM rollover_history
)

SELECT
    loan_id,
    roll_num,
    amount_paid,
    interest_due,

    CASE
        WHEN amount_paid > 0 THEN
            LEAST(amount_paid, interest_due)
        ELSE 0
    END AS interest_collected

FROM cycle_interest
ORDER BY loan_id, roll_num;
-- ======================================
-- Birds eye view of all interest collected from rolled over loans
-- ======================================
WITH rollover_history AS (
    SELECT
        loan_id,
        roll_num,
        amount_paid,
        amount_rolled,
        interest_rate,

        LAG(new_interest) OVER (
            PARTITION BY loan_id
            ORDER BY roll_num
        ) AS previous_interest

    FROM roll_over
),

cycle_interest AS (
    SELECT
        loan_id,
        roll_num,
        amount_paid,

        CASE
            WHEN roll_num = 1 THEN
                (amount_paid + amount_rolled)
                -
                ROUND(
                    (amount_paid + amount_rolled)
                    / (1 + interest_rate / 100),
                    2
                )
            ELSE previous_interest
        END AS interest_due

    FROM rollover_history
)

SELECT
    COALESCE(
        SUM(
            CASE
                WHEN amount_paid > 0 THEN
                    LEAST(amount_paid, interest_due)
                ELSE 0
            END
        ), 0
    ) AS total_rollover_interest_collected

FROM cycle_interest;


-- =============================================================================
-- Calculate all incoming funds from loans
-- =============================================================================
SELECT COALESCE(SUM(balance_remaining), 0) FROM loans
SELECT balance_remaining FROM loans


-- ==============================================================================================
-- DIVIDEND CALCULATION
-- section for the two forms of dividend calculation

-- ==============================================================================================
-- OVERPAYMENTS ADDED
-- ==============================================================================================


WITH rollover_history AS (
    SELECT
        loan_id,
        roll_num,
        amount_paid,
        amount_rolled,
        interest_rate,
        LAG(new_interest) OVER (
            PARTITION BY loan_id
            ORDER BY roll_num
        ) AS previous_interest
    FROM roll_over
),

closed_cycle_interest AS (
    SELECT
        loan_id,
        roll_num,
        amount_paid,
        CASE
            WHEN roll_num = 1 THEN
                (amount_paid + amount_rolled)
                -
                ROUND(
                    (amount_paid + amount_rolled)
                    / (1 + interest_rate / 100),
                    2
                )
            ELSE previous_interest
        END AS interest_due
    FROM rollover_history
),

rollover_interest_collected AS (
    SELECT
        COALESCE(
            SUM(
                CASE
                    WHEN amount_paid > 0 THEN
                        LEAST(amount_paid, interest_due)
                    ELSE 0
                END
            ), 0
        ) AS total
    FROM closed_cycle_interest
),

current_cycle_interest AS (
    SELECT
        COALESCE(
            SUM(
                LEAST(
                    GREATEST(COALESCE(amount_paid, 0), 0),
                    GREATEST(COALESCE(interest_amount, 0), 0)
                )
            ), 0
        ) AS total
    FROM loans
),

completed_loan_overpayments AS (
    SELECT
        COALESCE(
            SUM(amount_paid - total_repayable), 0
        ) AS total
    FROM loans
    WHERE status = 'completed'
      AND amount_paid > total_repayable
)

SELECT
    r.total AS rollover_interest_collected,
    c.total AS current_cycle_interest_collected,
    o.total AS completed_loan_overpayments,

    r.total + c.total AS total_interest_collected,

    r.total + c.total + o.total
        AS total_shareable_income

FROM rollover_interest_collected r
CROSS JOIN current_cycle_interest c
CROSS JOIN completed_loan_overpayments o;

-- ==============================================================================================
-- NO OVERPAYMENTS 
-- ==============================================================================================

WITH rollover_history AS (
    SELECT
        loan_id,
        roll_num,
        amount_paid,
        amount_rolled,
        interest_rate,
        LAG(new_interest) OVER (
            PARTITION BY loan_id
            ORDER BY roll_num
        ) AS previous_interest
    FROM roll_over
),

closed_cycle_interest AS (
    SELECT
        loan_id,
        roll_num,
        amount_paid,
        CASE
            WHEN roll_num = 1 THEN
                (amount_paid + amount_rolled)
                -
                ROUND(
                    (amount_paid + amount_rolled)
                    / (1 + interest_rate / 100),
                    2
                )
            ELSE previous_interest
        END AS interest_due
    FROM rollover_history
),

rollover_interest_collected AS (
    SELECT
        COALESCE(
            SUM(
                CASE
                    WHEN amount_paid > 0 THEN
                        LEAST(amount_paid, interest_due)
                    ELSE 0
                END
            ), 0
        ) AS total
    FROM closed_cycle_interest
),

current_cycle_interest AS (
    SELECT
        COALESCE(
            SUM(
                LEAST(
                    GREATEST(COALESCE(amount_paid, 0), 0),
                    GREATEST(COALESCE(interest_amount, 0), 0)
                )
            ), 0
        ) AS total
    FROM loans
)

SELECT
    r.total AS rollover_interest_collected,
    c.total AS current_cycle_interest_collected,
    r.total + c.total AS total_shareable_interest
FROM rollover_interest_collected r
CROSS JOIN current_cycle_interest c;

-- ==============================================================================
Current Net Worth, Gross Income, and Cash Position
-- ===============================================================================
WITH capital AS (
    SELECT COALESCE(SUM(amount), 0) AS total_capital
    FROM contributions
),
cash AS (
    SELECT
        (SELECT COALESCE(SUM(amount), 0) FROM contributions)
        + (SELECT COALESCE(SUM(amount), 0)
           FROM transactions
           WHERE transaction_type IN ('repayment', 'borrowing'))
        - (SELECT COALESCE(SUM(amount), 0)
           FROM transactions
           WHERE transaction_type IN (
               'loan_disbursement',
               'borrowing_repayment',
               'expense'
           ))
        - (SELECT COALESCE(SUM(amount), 0)
           FROM fees WHERE is_refunded = FALSE)
        + (SELECT COALESCE(SUM(amount), 0)
           FROM fees WHERE is_refunded = TRUE)
        AS cash_at_hand
),
repayments AS (
    SELECT COALESCE(SUM(balance_remaining), 0) AS incoming_repayments
    FROM loans
    WHERE status IN ('active', 'overdue', 'defaulted')
)
SELECT
    capital.total_capital,
    cash.cash_at_hand,
    repayments.incoming_repayments,

    capital.total_capital
        + cash.cash_at_hand
        + repayments.incoming_repayments AS total_current_worth
FROM capital, cash, repayments;

-- ==============================================================================
-- SUMMARY OF REPORT
-- ==============================================================================

WITH contribution_summary AS (
    SELECT
        COALESCE(SUM(amount), 0) AS total_contributions,
        COUNT(*) AS contribution_count
    FROM contributions
),

fee_summary AS (
    SELECT
        COALESCE(SUM(amount), 0) AS fees_collected,

        COALESCE(SUM(amount) FILTER (
            WHERE is_refunded = TRUE
        ), 0) AS fees_refunded,

        COALESCE(SUM(amount) FILTER (
            WHERE is_refunded = FALSE
        ), 0) AS net_fees,

        COALESCE(SUM(amount) FILTER (
            WHERE is_refunded = FALSE
        ), 0) AS total_bank_charges

    FROM fees
),

loan_summary AS (
    SELECT
        COUNT(*) AS total_loans,

        COUNT(*) FILTER (
            WHERE status = 'active'
        ) AS active_loans,

        COUNT(*) FILTER (
            WHERE status = 'completed'
        ) AS completed_loans,

        COUNT(*) FILTER (
            WHERE status = 'overdue'
        ) AS overdue_loans,

        COUNT(*) FILTER (
            WHERE status = 'defaulted'
        ) AS defaulted_loans,

        COALESCE(SUM(principal), 0) AS current_loan_principal,

        COALESCE(SUM(total_repayable), 0) AS current_total_repayable,

        COALESCE(SUM(balance_remaining), 0) AS outstanding_balance,

        COALESCE(SUM(amount_paid), 0) AS current_cycle_payments

    FROM loans
),

transaction_summary AS (
    SELECT
        COALESCE(SUM(amount) FILTER (
            WHERE transaction_type = 'repayment'
        ), 0) AS total_repayments_received,

        COALESCE(SUM(amount) FILTER (
            WHERE transaction_type = 'loan_disbursement'
        ), 0) AS total_loan_disbursements,

        COALESCE(SUM(amount) FILTER (
            WHERE transaction_type = 'borrowing'
        ), 0) AS total_borrowings,

        COALESCE(SUM(amount) FILTER (
            WHERE transaction_type = 'borrowing_repayment'
        ), 0) AS total_borrowing_repayments,

        COALESCE(SUM(amount) FILTER (
            WHERE transaction_type = 'expense'
        ), 0) AS total_expenses

    FROM transactions
),

rollover_interest AS (
    SELECT
        COALESCE(SUM(
            CASE
                WHEN amount_paid > 0 THEN
                    LEAST(amount_paid, interest_due)
                ELSE 0
            END
        ), 0) AS total
    FROM (
        SELECT
            amount_paid,
            CASE
                WHEN roll_num = 1 THEN
                    (amount_paid + amount_rolled)
                    -
                    ROUND(
                        (amount_paid + amount_rolled)
                        / (1 + interest_rate / 100),
                        2
                    )
                ELSE previous_interest
            END AS interest_due
        FROM (
            SELECT
                amount_paid,
                amount_rolled,
                interest_rate,
                roll_num,
                LAG(new_interest) OVER (
                    PARTITION BY loan_id
                    ORDER BY roll_num
                ) AS previous_interest
            FROM roll_over
        ) h
    ) x
),

current_interest AS (
    SELECT
        COALESCE(SUM(
            LEAST(
                GREATEST(COALESCE(amount_paid, 0), 0),
                GREATEST(COALESCE(interest_amount, 0), 0)
            )
        ), 0) AS total
    FROM loans
),

overpayment_summary AS (
    SELECT
        COALESCE(SUM(amount_paid - total_repayable), 0) AS total
    FROM loans
    WHERE status = 'completed'
      AND amount_paid > total_repayable
)

SELECT
    -- CONTRIBUTIONS AND CAPITAL
    c.total_contributions,
    c.contribution_count,

	-- BANK CHARGES
	f.total_bank_charges,

    -- FEES
    f.fees_collected,
    f.fees_refunded,
    f.fees_collected - f.fees_refunded AS net_fees,

    -- CASH POSITION
    c.total_contributions
    + t.total_repayments_received
    + t.total_borrowings
    - t.total_loan_disbursements
    - t.total_borrowing_repayments
    - t.total_expenses
    - f.total_bank_charges AS cash_at_hand,

    -- LOAN PORTFOLIO
    l.total_loans,
    l.active_loans,
    l.completed_loans,
    l.overdue_loans,
    l.defaulted_loans,
    l.current_loan_principal,
    l.current_total_repayable,
    l.outstanding_balance,
    l.current_cycle_payments,

    -- CASH MOVEMENT
    t.total_repayments_received,
    t.total_loan_disbursements,
    t.total_borrowings,
    t.total_borrowing_repayments,
    t.total_expenses,

    -- PROFIT / INTEREST
    ri.total AS rollover_interest_collected,
    ci.total AS current_cycle_interest_collected,

    ri.total + ci.total AS total_interest_collected,

    o.total AS completed_loan_overpayments,

    ri.total + ci.total + o.total
        AS total_shareable_income

FROM contribution_summary c
CROSS JOIN fee_summary f
CROSS JOIN loan_summary l
CROSS JOIN transaction_summary t
CROSS JOIN rollover_interest ri
CROSS JOIN current_interest ci
CROSS JOIN overpayment_summary o;
