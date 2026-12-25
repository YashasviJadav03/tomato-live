-- The PostGIS image enables its extension before this script runs.
\getenv migration_password MIGRATION_PASSWORD
\getenv app_password APP_DATABASE_PASSWORD

CREATE ROLE tomato_migrator LOGIN PASSWORD :'migration_password';
CREATE ROLE tomato_app LOGIN PASSWORD :'app_password';

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO tomato_migrator;
GRANT USAGE ON SCHEMA public TO tomato_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tomato_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO tomato_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tomato_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO tomato_app;
