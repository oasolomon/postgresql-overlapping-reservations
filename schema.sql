-- Each strategy will use these same users, resources, and reservation fields.
CREATE TABLE IF NOT EXISTS public.users (
    user_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS public.resources (
    resource_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    resource_name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS public.reservations (
    reservation_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES public.users (user_id),
    resource_id INTEGER NOT NULL REFERENCES public.resources (resource_id),
    start_time TIMESTAMPTZ NOT NULL,
    end_time TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT reservations_positive_duration CHECK (end_time > start_time)
);

CREATE INDEX IF NOT EXISTS reservations_resource_time_idx
    ON public.reservations (resource_id, start_time, end_time);

-- The exclusion constraint will be added only for its own experiment.
-- Keeping it out of this shared schema lets us test each strategy independently.
