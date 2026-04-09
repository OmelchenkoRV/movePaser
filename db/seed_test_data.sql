-- Seed data for email integration tests in CI
--
-- Purpose: Create minimal test data needed for email tests to pass
-- Usage: psql -h localhost -U postgres -d rightmove_test -f db/seed_test_data.sql
--
-- Prerequisites: Database schema must be initialized first (tables created)

\echo '🌱 Seeding test data for email integration tests...'

-- ========================================
-- 1. Create lookup data for reference tables
-- ========================================

-- Property types
INSERT INTO property_types (name) VALUES
    ('Terraced house'),
    ('Detached house'),
    ('Flat'),
    ('Semi-detached')
ON CONFLICT (name) DO NOTHING;

-- Offer types
INSERT INTO offer_types (name) VALUES
    ('For sale'),
    ('For rent')
ON CONFLICT (name) DO NOTHING;

-- Statuses
INSERT INTO statuses (name) VALUES
    ('Available'),
    ('Under Offer'),
    ('Sold STC')
ON CONFLICT (name) DO NOTHING;

\echo '  ✓ Lookup tables seeded'

-- ========================================
-- 2. Create hierarchical places
-- ========================================

-- County
INSERT INTO places (name, place_type, parent_id)
VALUES ('Surrey', 'county', NULL)
ON CONFLICT (name, place_type, parent_id) DO NOTHING;

-- Towns under Surrey
DO $$
DECLARE
    surrey_id INTEGER;
    epsom_id INTEGER;
    kingston_id INTEGER;
    surbiton_id INTEGER;
BEGIN
    SELECT id INTO surrey_id FROM places WHERE name = 'Surrey' AND place_type = 'county';

    -- Create towns
    INSERT INTO places (name, place_type, parent_id)
    VALUES ('Epsom', 'town', surrey_id)
    ON CONFLICT (name, place_type, parent_id) DO NOTHING
    RETURNING id INTO epsom_id;

    INSERT INTO places (name, place_type, parent_id)
    VALUES ('Kingston upon Thames', 'town', surrey_id)
    ON CONFLICT (name, place_type, parent_id) DO NOTHING
    RETURNING id INTO kingston_id;

    INSERT INTO places (name, place_type, parent_id)
    VALUES ('Surbiton', 'town', surrey_id)
    ON CONFLICT (name, place_type, parent_id) DO NOTHING
    RETURNING id INTO surbiton_id;

    -- Get IDs if they weren't just created
    IF epsom_id IS NULL THEN
        SELECT id INTO epsom_id FROM places WHERE name = 'Epsom' AND place_type = 'town';
    END IF;
    IF kingston_id IS NULL THEN
        SELECT id INTO kingston_id FROM places WHERE name = 'Kingston upon Thames' AND place_type = 'town';
    END IF;
    IF surbiton_id IS NULL THEN
        SELECT id INTO surbiton_id FROM places WHERE name = 'Surbiton' AND place_type = 'town';
    END IF;

    -- Create localities
    INSERT INTO places (name, place_type, parent_id)
    VALUES ('West Ewell', 'locality', epsom_id)
    ON CONFLICT (name, place_type, parent_id) DO NOTHING;
END $$;

\echo '  ✓ Places hierarchy created'

-- ========================================
-- 3. Create addresses
-- ========================================

DO $$
DECLARE
    place1_id INTEGER;
    place2_id INTEGER;
    place3_id INTEGER;
    addr1_id INTEGER;
    addr2_id INTEGER;
    addr3_id INTEGER;
BEGIN
    -- Get place IDs
    SELECT id INTO place1_id FROM places WHERE name = 'West Ewell' AND place_type = 'locality';
    SELECT id INTO place2_id FROM places WHERE name = 'Kingston upon Thames' AND place_type = 'town';
    SELECT id INTO place3_id FROM places WHERE name = 'Surbiton' AND place_type = 'town';

    -- Create addresses
    INSERT INTO addresses (building, place_id, display_address)
    VALUES (NULL, place1_id, 'West Ewell, Epsom, Surrey')
    ON CONFLICT (building, place_id) DO NOTHING
    RETURNING id INTO addr1_id;

    INSERT INTO addresses (building, place_id, display_address)
    VALUES (NULL, place2_id, 'Kingston upon Thames, Surrey')
    ON CONFLICT (building, place_id) DO NOTHING
    RETURNING id INTO addr2_id;

    INSERT INTO addresses (building, place_id, display_address)
    VALUES (NULL, place3_id, 'Surbiton, Surrey')
    ON CONFLICT (building, place_id) DO NOTHING
    RETURNING id INTO addr3_id;

    -- Get IDs if they weren't just created
    IF addr1_id IS NULL THEN
        SELECT id INTO addr1_id FROM addresses WHERE place_id = place1_id LIMIT 1;
    END IF;
    IF addr2_id IS NULL THEN
        SELECT id INTO addr2_id FROM addresses WHERE place_id = place2_id LIMIT 1;
    END IF;
    IF addr3_id IS NULL THEN
        SELECT id INTO addr3_id FROM addresses WHERE place_id = place3_id LIMIT 1;
    END IF;
END $$;

\echo '  ✓ Addresses created'

-- ========================================
-- 4. Create test user with notifications enabled
-- ========================================

INSERT INTO users (email, name, is_active, is_verified, preferences)
VALUES (
    'test@example.com',
    'Test User',
    true,
    true,
    '{"notifications_enabled": true}'::jsonb
)
ON CONFLICT (email) DO UPDATE
SET
    name = EXCLUDED.name,
    is_active = EXCLUDED.is_active,
    is_verified = EXCLUDED.is_verified,
    preferences = EXCLUDED.preferences;

\echo '  ✓ Test user created: test@example.com'

-- ========================================
-- 5. Create property snapshots
-- ========================================

DO $$
DECLARE
    test_user_id BIGINT;
    property_type_1 INTEGER;
    property_type_2 INTEGER;
    property_type_3 INTEGER;
    offer_type_id INTEGER;
    status_available INTEGER;
    status_under_offer INTEGER;
    addr1_id INTEGER;
    addr2_id INTEGER;
    addr3_id INTEGER;
    property_1_id UUID := gen_random_uuid();
    property_2_id UUID := gen_random_uuid();
    property_2_prev_id UUID := gen_random_uuid();
    property_3_id UUID := gen_random_uuid();
    property_3_prev_id UUID := gen_random_uuid();
BEGIN
    -- Get reference IDs
    SELECT id INTO test_user_id FROM users WHERE email = 'test@example.com';
    SELECT id INTO property_type_1 FROM property_types WHERE name = 'Terraced house';
    SELECT id INTO property_type_2 FROM property_types WHERE name = 'Detached house';
    SELECT id INTO property_type_3 FROM property_types WHERE name = 'Flat';
    SELECT id INTO offer_type_id FROM offer_types WHERE name = 'For sale';
    SELECT id INTO status_available FROM statuses WHERE name = 'Available';
    SELECT id INTO status_under_offer FROM statuses WHERE name = 'Under Offer';

    SELECT id INTO addr1_id FROM addresses WHERE display_address = 'West Ewell, Epsom, Surrey';
    SELECT id INTO addr2_id FROM addresses WHERE display_address = 'Kingston upon Thames, Surrey';
    SELECT id INTO addr3_id FROM addresses WHERE display_address = 'Surbiton, Surrey';

    -- Property 1: NEW snapshot (created 2 hours ago)
    INSERT INTO properties (
        id, property_id, property_type_id, offer_type_id, status_id, address_id,
        url, price, bedrooms, description, added_on, created_at
    ) VALUES (
        property_1_id,
        '123456',
        property_type_1,
        offer_type_id,
        status_available,
        addr1_id,
        'https://www.rightmove.co.uk/properties/123456',
        450000,
        '3',
        'Beautiful 3 bedroom terraced house in excellent condition',
        (now() - interval '2 hours')::date::text,
        now() - interval '2 hours'
    )
    ON CONFLICT (id) DO NOTHING;

    -- Property 2: PRICE_CHANGE - create previous snapshot first
    INSERT INTO properties (
        id, property_id, property_type_id, offer_type_id, status_id, address_id,
        url, price, bedrooms, description, added_on, created_at
    ) VALUES (
        property_2_prev_id,
        '234567',
        property_type_2,
        offer_type_id,
        status_available,
        addr2_id,
        'https://www.rightmove.co.uk/properties/234567',
        450000,
        '4',
        'Spacious 4 bedroom detached house with large garden',
        (now() - interval '10 days')::date::text,
        now() - interval '10 days'
    )
    ON CONFLICT (id) DO NOTHING;

    -- Property 2: Current snapshot with reduced price
    INSERT INTO properties (
        id, property_id, property_type_id, offer_type_id, status_id, address_id,
        url, price, bedrooms, description, added_on, reduced_on, created_at
    ) VALUES (
        property_2_id,
        '234567',
        property_type_2,
        offer_type_id,
        status_available,
        addr2_id,
        'https://www.rightmove.co.uk/properties/234567',
        420000,
        '4',
        'Spacious 4 bedroom detached house with large garden',
        (now() - interval '10 days')::date::text,
        (now() - interval '1 hour')::date::text,
        now() - interval '1 hour'
    )
    ON CONFLICT (id) DO NOTHING;

    -- Property 3: STATUS_CHANGE - create previous snapshot first
    INSERT INTO properties (
        id, property_id, property_type_id, offer_type_id, status_id, address_id,
        url, price, bedrooms, description, added_on, created_at
    ) VALUES (
        property_3_prev_id,
        '345678',
        property_type_3,
        offer_type_id,
        status_available,
        addr3_id,
        'https://www.rightmove.co.uk/properties/345678',
        395000,
        '2',
        'Modern 2 bedroom flat in great location',
        (now() - interval '5 days')::date::text,
        now() - interval '5 days'
    )
    ON CONFLICT (id) DO NOTHING;

    -- Property 3: Current snapshot with status change
    INSERT INTO properties (
        id, property_id, property_type_id, offer_type_id, status_id, address_id,
        url, price, bedrooms, description, added_on, created_at
    ) VALUES (
        property_3_id,
        '345678',
        property_type_3,
        offer_type_id,
        status_under_offer,
        addr3_id,
        'https://www.rightmove.co.uk/properties/345678',
        395000,
        '2',
        'Modern 2 bedroom flat in great location',
        (now() - interval '5 days')::date::text,
        now() - interval '3 hours'
    )
    ON CONFLICT (id) DO NOTHING;

    RAISE NOTICE '✅ Test data seeded successfully:';
    RAISE NOTICE '  - User: test@example.com (ID: %)', test_user_id;
    RAISE NOTICE '  - Property snapshots: 5 (1 new, 2 price change, 2 status change)';
END $$;
