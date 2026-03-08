-- Seed Data: Initial place transitions for Great Ashby and Aston areas
-- Created: 2026-02-09
-- Purpose: Define market search behavior to match Rightmove expectations

-- Note: Run this AFTER restoring canonical place hierarchies

-- ============================================================================
-- Great Ashby → Stevenage (for market searches)
-- ============================================================================
-- Context: Great Ashby is administratively in North Hertfordshire district,
-- but appears in Rightmove searches for Stevenage and has "Stevenage" in addresses

INSERT INTO place_transitions (
    source_place_id,
    target_place_id,
    context,
    rule_type,
    priority,
    reason,
    created_by
)
SELECT
    north_herts.id,
    stevenage.id,
    'market_search',
    'override',
    100,
    'Great Ashby properties appear in Rightmove Stevenage searches despite being in North Hertfordshire admin district. Properties have SG1 postcodes and "Stevenage" in display addresses.',
    'migration_2026_02_09'
FROM
    (SELECT id FROM places WHERE name = 'North Hertfordshire' AND place_type = 'town') north_herts,
    (SELECT id FROM places WHERE name = 'Stevenage' AND place_type = 'town') stevenage
ON CONFLICT (source_place_id, context, priority) DO NOTHING;

-- ============================================================================
-- Aston, Datchworth & Walkern → Stevenage (for market searches)
-- ============================================================================
-- Context: Some properties in this East Hertfordshire locality have SG2 postcodes
-- and "Stevenage" in addresses, appearing in Stevenage market searches

INSERT INTO place_transitions (
    source_place_id,
    target_place_id,
    context,
    rule_type,
    priority,
    reason,
    created_by
)
SELECT
    east_herts.id,
    stevenage.id,
    'market_search',
    'override',
    100,
    'Properties in Aston with SG2 postcodes appear in Rightmove Stevenage searches. Example: Chalkdown, Stevenage, SG2 7BN.',
    'migration_2026_02_09'
FROM
    (SELECT id FROM places WHERE name = 'East Hertfordshire' AND place_type = 'town') east_herts,
    (SELECT id FROM places WHERE name = 'Stevenage' AND place_type = 'town') stevenage
ON CONFLICT (source_place_id, context, priority) DO NOTHING;

-- ============================================================================
-- Verification Queries
-- ============================================================================

-- Check transitions were created
SELECT
    source.name || ' → ' || target.name as transition,
    pt.context,
    pt.rule_type,
    pt.reason
FROM place_transitions pt
JOIN places source ON pt.source_place_id = source.id
JOIN places target ON pt.target_place_id = target.id
WHERE pt.created_by = 'migration_2026_02_09';

-- Test the transformation function
SELECT
    'North Hertfordshire' as original,
    resolved_name as becomes,
    transition_applied,
    transition_reason
FROM apply_place_transition(
    (SELECT id FROM places WHERE name = 'North Hertfordshire' AND place_type = 'town'),
    'market_search'
);

-- Expected result:
-- original              | becomes    | transition_applied | transition_reason
-- North Hertfordshire   | Stevenage  | true              | Great Ashby properties appear in Rightmove...
