-- Re-running setup preserves existing data and adds no duplicate names.
INSERT INTO public.users (username)
VALUES ('alice'), ('bob')
ON CONFLICT (username) DO NOTHING;

INSERT INTO public.resources (resource_name)
VALUES ('Room A'), ('Room B'), ('Room C')
ON CONFLICT (resource_name) DO NOTHING;
