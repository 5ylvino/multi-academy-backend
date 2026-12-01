-- Runtime roles: data access only, never superusers, never BYPASSRLS. Change the passwords
-- outside dev.
-- masms_app: school-facing work. Tenant isolation always applies; no access to the console schema.
CREATE ROLE masms_app LOGIN PASSWORD 'app' NOSUPERUSER NOBYPASSRLS;
-- masms_console: the owner console and platform-wide jobs. Inherits the app role's rights, and is
-- the only role (besides the owner) that can lift tenant isolation or read the console schema.
CREATE ROLE masms_console LOGIN PASSWORD 'console' NOSUPERUSER NOBYPASSRLS;
GRANT masms_app TO masms_console;
