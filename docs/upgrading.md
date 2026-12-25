# Upgrading

Update your checkout and restart. The app brings the database up to date when it starts, including databases from versions older than the migrations, and refuses to start if a migration fails.

```bash
git pull
docker compose pull
docker compose up -d
```

The compose file follows the newest release. To stay on one version, set the image tag in `docker-compose.yml` to that version, such as `0.3.0`.

If you build the image from source, skip the pull and run `docker compose up -d --build`.

## Going back to an older version

Undo its schema changes first, while the newer version is still installed:

```bash
docker compose exec booru-scraper alembic history
docker compose exec booru-scraper alembic downgrade <revision the older version shipped>
```

Then switch versions. Downgrades keep your data, except for what a column being dropped held. Going back past the settings page drops saved settings, so copy them to `.env` first.
