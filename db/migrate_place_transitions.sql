-- Migration: Add place_transitions table for read-time geography transformation
-- Created: 2026-02-09
-- Purpose: Enable context-aware place transformations without mutating canonical data

-- Step 1: Create ENUM types
CREATE TYPE transition_context_enum AS ENUM (
    'market_search',      -- Emulate Rightmove/Zoopla search behavior
    'ui_display',         -- What users expect to see
    'external_api',       -- Admin truth only (canonical)
    'analytics',          -- Consistent geography for reporting
    'email_alerts'        -- User-facing notifications
);

CREATE TYPE transition_rule_enum AS ENUM (
    'override',           -- Replace source with target completely
    'promote',            -- Treat as belonging to target (keep both)
    'alias',              -- Show both names
    'collapse'            -- Roll up multiple places into one
);

-- Step 2: Create place_transitions table
CREATE TABLE place_transitions (
    id SERIAL PRIMARY KEY,

    -- Core mapping
    source_place_id INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,
    target_place_id INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,

    -- Context controls when this applies
    context transition_context_enum NOT NULL,

    -- Rule type controls how it applies
    rule_type transition_rule_enum NOT NULL DEFAULT 'override',

    -- Priority for conflict resolution (higher = wins)
    priority INTEGER NOT NULL DEFAULT 100,

    -- Metadata
    reason TEXT,                    -- Why this rule exists
    effective_from TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    effective_until TIMESTAMPTZ,    -- NULL = no expiry
    created_by TEXT,                -- Who created this rule
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Constraints
    CONSTRAINT no_self_transition CHECK (source_place_id != target_place_id),
    CONSTRAINT priority_positive CHECK (priority > 0),

    -- Unique per context (allow multiple contexts for same source)
    UNIQUE(source_place_id, context, priority)
);

-- Step 3: Create indexes for performance
CREATE INDEX idx_transitions_source ON place_transitions(source_place_id);
CREATE INDEX idx_transitions_target ON place_transitions(target_place_id);
CREATE INDEX idx_transitions_context ON place_transitions(context);
CREATE INDEX idx_transitions_active ON place_transitions(effective_from, effective_until)
    WHERE effective_until IS NULL OR effective_until > NOW();

-- Step 4: Create helper function to apply transitions
CREATE OR REPLACE FUNCTION apply_place_transition(
    p_place_id INTEGER,
    p_context transition_context_enum DEFAULT 'market_search'
)
RETURNS TABLE(
    resolved_place_id INTEGER,
    resolved_name TEXT,
    resolved_type place_type_enum,
    transition_applied BOOLEAN,
    transition_rule transition_rule_enum,
    transition_reason TEXT
) AS $$
BEGIN
    RETURN QUERY
    WITH active_transitions AS (
        SELECT
            pt.source_place_id,
            pt.target_place_id,
            pt.rule_type,
            pt.priority,
            pt.reason
        FROM place_transitions pt
        WHERE pt.source_place_id = p_place_id
          AND pt.context = p_context
          AND pt.effective_from <= NOW()
          AND (pt.effective_until IS NULL OR pt.effective_until > NOW())
        ORDER BY pt.priority DESC
        LIMIT 1
    ),
    resolved AS (
        SELECT
            COALESCE(at.target_place_id, p_place_id) as place_id,
            at.rule_type,
            at.reason,
            at.target_place_id IS NOT NULL as was_transitioned
        FROM active_transitions at
        RIGHT JOIN (SELECT 1) dummy ON TRUE
    )
    SELECT
        r.place_id,
        p.name,
        p.place_type,
        r.was_transitioned,
        r.rule_type,
        r.reason
    FROM resolved r
    JOIN places p ON p.id = r.place_id;
END;
$$ LANGUAGE plpgsql STABLE ROWS 1;    -- one row: the planner's default of 1,000 a call misled every plan of properties_summary

-- Step 5: Create audit view
CREATE OR REPLACE VIEW place_transitions_audit AS
SELECT
    pt.id,
    source.name as source_place,
    source.place_type as source_type,
    target.name as target_place,
    target.place_type as target_type,
    pt.context,
    pt.rule_type,
    pt.priority,
    pt.reason,
    pt.effective_from,
    pt.effective_until,
    pt.created_by,
    pt.created_at,
    CASE
        WHEN pt.effective_until IS NULL THEN 'active'
        WHEN pt.effective_until > NOW() THEN 'active'
        ELSE 'expired'
    END as status
FROM place_transitions pt
JOIN places source ON pt.source_place_id = source.id
JOIN places target ON pt.target_place_id = target.id
ORDER BY pt.created_at DESC;

-- Step 6: Add comments
COMMENT ON TABLE place_transitions IS 'Defines context-aware transformations of places at read-time, preserving canonical postcode.io data';
COMMENT ON COLUMN place_transitions.source_place_id IS 'Canonical place from postcode.io';
COMMENT ON COLUMN place_transitions.target_place_id IS 'What it should become in this context';
COMMENT ON COLUMN place_transitions.context IS 'When this transformation applies (market_search, ui_display, etc)';
COMMENT ON COLUMN place_transitions.rule_type IS 'How to apply the transformation (override, promote, alias, collapse)';
COMMENT ON COLUMN place_transitions.priority IS 'Higher priority wins if multiple rules apply (default: 100)';
COMMENT ON COLUMN place_transitions.reason IS 'Business justification for this rule';
COMMENT ON COLUMN place_transitions.effective_from IS 'When this rule becomes active';
COMMENT ON COLUMN place_transitions.effective_until IS 'When this rule expires (NULL = never)';

COMMENT ON FUNCTION apply_place_transition IS 'Resolves a place_id to its transformed version for a given context';
