# Putting the app online

The app needs one computer that is always on, with a folder that is kept. Do not run
two copies against the same folder.

## On a small Linux server

Any provider's smallest Ubuntu server is enough. You also need a domain name, such as
`books.example.com`, with its **A record** pointing at the server's IP address.

1. Sign in to the server and install Docker with the
   [official steps](https://docs.docker.com/engine/install/ubuntu/).
2. Get the code:

   ```bash
   git clone https://github.com/siglyph/CLFinancialTracker.git
   cd CLFinancialTracker
   cp .env.example .env
   nano .env
   ```

3. In `.env`, fill in `DOMAIN` and `SETUP_CODE`, and `ANTHROPIC_API_KEY` if you want
   receipts read. The setup code can be any phrase. It stops a stranger from creating
   the first account before you do.
4. Start it:

   ```bash
   sudo docker compose up -d --build
   ```

5. Open `https://your-domain`, type the setup code, and create your account. Add the
   others under **More, People and passwords**.

On each phone, open the site and choose **Add to Home Screen** from the browser's menu.
It then opens like an app.

### Update it

```bash
cd CLFinancialTracker
git pull
sudo docker compose up -d --build
```

If the update changes the database, the app first saves a copy in `data/backups`.

### If something is wrong

```bash
sudo docker compose logs app --tail 50
```

## On a hosting service

Services that build a `Dockerfile` also work, such as Railway, Render or Fly.io. Each
needs:

- a **persistent disk** mounted at `/data`. Without one, the books are erased every
  time the app restarts;
- **one** instance, not several;
- the variables `SETUP_CODE`, `FORWARDED_ALLOW_IPS=*` and, for receipts,
  `ANTHROPIC_API_KEY`.

## Backups

The app copies its database into `data/backups` every day and keeps 30 copies. They are
on the same disk as the original, so they help with a mistake but not with a lost
server. Once a week, use **More, Download everything** and keep the file somewhere else.

### Restore

1. Stop the app: `sudo docker compose down`.
2. Move the old `data` folder out of the way: `mv data data-old`.
3. Unzip the download into a new `data` folder: `unzip chateau-leonor-books-*.zip -d data`.
   To use a daily copy instead, copy that file to `data/books.db`, and copy
   `data-old/files` to `data/files`.
4. Start it again: `sudo docker compose up -d`.

Everyone has to sign in again. Passwords stay the same.
