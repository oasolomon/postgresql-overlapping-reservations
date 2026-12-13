-- Applied only to the exclusion-constraint experiment's own database.
-- btree_gist lets one GiST index combine integer equality with range overlap.
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- '[)' includes the start and excludes the end, so adjacent bookings may touch.
ALTER TABLE public.reservations
    ADD CONSTRAINT reservations_no_overlap
    EXCLUDE USING gist (
        resource_id WITH =,
        tstzrange(start_time, end_time, '[)') WITH &&
    );
