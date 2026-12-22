# Wireless Awareness Drive Archive

This dashboard accepts CSV snapshots from Wireless Awareness and stores them in SQLite on your Docker host. It has no external service dependencies during use.

## Deploy with Portainer

To deploy from GitHub on Docker Standalone, select **Stacks → Add stack → Git repository** in Portainer. Enter the repository URL, use `refs/heads/main` as the reference, and set the Compose path to `compose.git.yaml`. Enable authentication for the private repository and use a GitHub credential that can read it. This stack builds the image from the repository's Dockerfile.

### Deploy from a locally built image

Copy this directory to the Docker host that Portainer manages. From that directory on the host, build the image:

```sh
docker build -t wireless-dashboard:local .
```

In Portainer on that Docker Standalone environment, open **Stacks → Add stack** and upload `compose.yaml` or paste it into the web editor. Use the same Docker host for the build and stack.

After deploying either stack, open `http://YOUR_DOCKER_HOST_IP:8097` on your home network. To choose a different host port, set `DASHBOARD_HOST_PORT` in Portainer and use that port in the browser address.

The `wireless-data` Docker volume stores the SQLite database. Keep it when replacing the container. The dashboard is intended for a trusted home LAN. The dashboard uses HTTP without sign-in, so anyone who can reach the port can view and upload snapshots. Keep it off internet-facing routes.

## Import and explore

1. End a drive and tap **Save snapshot** in Wireless Awareness. Choose **Include names** if you want name search and comparisons.
2. Open the dashboard on your phone or PC and choose **Import CSV files**. Select one or more exports from Downloads.
3. Open a snapshot to search and sort its readings, filter by radio, device type, or watch status, and open a row’s **Details** to act on its exact name or address. Use **Compare uploads** for archive-wide review and repeated sightings.
4. Filter by inferred device type or search by broadcast name. Check individual signals, check the table header for the current page, or click **Select all matching** to include every page. Apply **Mark Known** or **Ignore** to the selection. Open a name for evidence, aliases, and individual status changes. Labels and statuses are stored in SQLite.
5. Open a name's snapshot map to see which of the last 24 exports contained it. Select a square to review that export. The signal chart shows its strongest saved reading in each matching export.

### Reception map

On Android, enable **Record sighting locations** before starting Drive mode. At export, turn on **Include location points**. Include names to compare a named signal across exports, or include MAC addresses to use **Map this address** from a snapshot row. CSVs without locations still import normally.

The **Map** page loads points from all uploads automatically. The map shows where the phone was when it heard a signal. Blue dots are sampled sightings and orange dots mark receptions that triggered beeps. Click a point for time, RSSI, the Android location source when recorded, and the reported accuracy circle. The signal view describes the spread of the plotted phone locations. A signal heard across separate areas could have moved, could have a longer reception range, or could share a name or address with another radio. Points are sampled and capped, and the dashboard plots at most 1,200 per selection.

Coordinates stay in your dashboard database. Enable **Load OpenStreetMap tiles** to show streets and remember that choice in this browser. That sends tile requests for the visible area to OpenStreetMap. Points can be viewed without the basemap.

### Import rules

Under **Rules → Import rules**, choose **Device type → Printer → Ignore** and add the rule. You can also match text anywhere in a broadcast name, regardless of case. Rules run in the order added and apply to named signals without a saved label. Use **Apply to existing unlabeled signals** to run them against the archive. Removing a rule stops future applications of it. Use the inventory status controls to revise earlier labels.

Choose **Name matches regex** to save a case-insensitive [RE2 pattern](https://github.com/google/re2/wiki/Syntax). Use `^UKNOWN_` to match names beginning with that prefix, or `^(UKNOWN|UNKNOWN)_` to match both spellings.

### Bring over phone rules

1. On the phone, open **Watch rules → Export rules for dashboard**. The JSON file is saved to Downloads.
2. Choose **Import phone rules** on the dashboard and select the JSON. Import again after changing the phone rules to replace the dashboard's copy. Dashboard-created rules and saved labels are kept.
3. Include names in CSVs for name rules. Enable **Include MAC addresses and BLE IDs** when saving a snapshot if you want address or BLE identifier rules to match. Existing CSVs can match only fields they contain.

Phone rules can include name regex and mutes for unnamed BLE and Wi-Fi signals. An unnamed rule only applies when the CSV provided a broadcast-name column and the row's name was empty. Older imports without stored name presence cannot distinguish unnamed devices from redacted names.

Phone mutes hide matching rows in snapshot details. Use **Show phone-muted readings** to show them again. In the name inventory, a group is ignored by phone rules when all of its archived readings match a mute. Otherwise, a watch match appears under **Saved** unless it has a dashboard label or status. Archive totals and charts still count the imported readings.

### Send rules back to Android

Use **Watch** or **Mute** directly on a snapshot row. The buttons match the exact broadcast name when present and fall back to the exact address. Open **Details** to choose either scope explicitly and see rules already imported from Android or queued on the dashboard. Duplicate actions for the same radio and matcher reuse the existing rule.

Go to **Rules to send to your phone → Download phone rules**. Move the JSON file to the phone and choose **Watch rules → Import dashboard rules**. Import replaces the action for an identical matcher and keeps other phone rules. Removing a rule from the dashboard download list leaves any copies you previously imported on the phone.

The importer recognizes the app's timestamped filenames and uses the upload time for other filenames. It skips byte-identical files already in the archive. Snapshots can overlap and can reuse broadcast names. The CSV carries one latest RSSI and a sample count per observation, so the graphs describe saved observations and comparisons across exports.

Use **Export full archive** for a ZIP containing a consistent SQLite backup, the stored snapshot, observation, and GPS tables as CSV, and rules and labels as JSON. The ZIP contains the data the dashboard retained from your imports, including opted-in GPS points and addresses.

### Optional WiGLE lookup

In Portainer, set the stack environment variables **WIGLE_API_NAME** and **WIGLE_API_TOKEN** to your WiGLE API credentials and redeploy. Open a Wi-Fi signal's **Details** on Android or the dashboard and tap **Look up in WiGLE**. The phone asks for the dashboard URL on first use, for example `http://192.168.1.20:8097`. The dashboard sends the selected access-point address to WiGLE on demand and displays an exact historical match when available.

The credentials stay on the server. WiGLE results are displayed separately from local reception locations and are not added to the archive. The phone's offline drive scanning remains available.

### Shared Drive over mobile data

1. Set a unique **TEAM_ADMIN_TOKEN** of at least 32 characters in the existing Portainer stack and redeploy. Open **Shared Drive** on your home dashboard and unlock it with the token. **Publish current phone rules** takes a copy of the imported phone rules and queued dashboard rules for the team. Publish again after changes you want to share.
2. Give your dashboard a public HTTPS address for the three phone endpoints only. For example, on an existing Caddy server pointed at the dashboard host:

   ```caddy
   team.example.com {
       @phone path /api/team/v1/enroll /api/team/v1/rules /api/team/v1/events
       handle @phone {
           reverse_proxy 192.168.1.20:8097
       }
       respond 404
   }
   ```

   Replace the domain and internal IP with yours. Keep the Docker dashboard port on the home network. The public endpoint needs a reachable HTTPS route from mobile data.
3. Create a one-time invitation per phone and share the HTTPS URL and code with that member. In the APK, open **Watch rules → Shared Drive → Join a team**, enter the URL and code, and turn on **Share watched sightings** and **Record sighting locations** before driving.

Shared Drive downloads published rules and checks for updates during a drive. Phone-level mutes can suppress local matches. A shared watch hit with a usable location sends the matching rule ID, event, time, GPS accuracy, phone reception coordinates, and optional RSSI. It does not upload whole snapshots or the observed radio address. The live map refreshes every five seconds, and recent offline hits are queued on the phone for retry. The map shows the last 30 days and the latest 1,000 points. Revoke a member under **Shared Drive** to stop future submissions from that phone.

#### Cloudflare Tunnel with a dashboard login

Use two hostnames on your existing tunnel. Keep the dashboard port reachable only from your home network or connector.

1. Create a [self-hosted Access application](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/) for your browser hostname, such as `dashboard.example.com`. Allow just the administrator email addresses. [One-time PIN](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/) lets those users sign in with an emailed code. Enable [origin-side Access token validation](https://developers.cloudflare.com/tunnel/reference/origin-parameters/#access) for this tunnel route using the Access application's audience tag. The dashboard still asks for its team admin token before opening Shared Drive.
2. Route a separate hostname, such as `sightings.example.com`, to the same origin with the exact path expression `^/api/team/v1/(enroll|rules|events)$` and an unmatched-traffic 404. Set the route's HTTP Host Header override to the phone hostname. In Portainer set **TEAM_PUBLIC_HOST** to that same bare hostname. This adds an origin-side allowlist for the three paths and their expected HTTP methods. Scope the browser Access application to the dashboard hostname. Phones authenticate using their one-time invite and saved member token.
3. Use the phone hostname's HTTPS URL when joining on Android. In a private browser window, the dashboard hostname should request an Access login. The phone hostname should return 404 for the homepage, archive, and admin paths, and `/api/team/v1/rules` should return 401 without a member token.

The [cloudflared example](cloudflared.example.yml) is for a locally managed tunnel. Replace the example hostnames, private origin, credentials path, team name, and audience tag. For a remotely managed tunnel, configure the same hostname rules, phone path expression, Host override, and Access validation in the Cloudflare dashboard. Enable **Disable Chunked Encoding** in the tunnel origin settings because the dashboard reads POST bodies using a content length.

For a local preview without Docker, run `python -m pip install -r requirements.txt` and `python server.py` in this directory, then open `http://127.0.0.1:8080`.

## MikroTik Sensors bench preview

Open **Sensors** in the dashboard navigation. Use the existing dashboard admin token to unlock it, choose **Add sensor**, enter the collector password, and save. Then run **Test connection** before **Run test scan**. **View diagnostics** shows the returned fields, reply types, first reply time, terminal status and scan rows. Fixture retrieval requests an existing file by exact name and displays the byte count and digest if RouterOS returns its contents. It does not delete or alter the fixture.

Backend settings for an isolated bench deployment:

| Setting | Purpose |
| --- | --- |
| `TEAM_ADMIN_TOKEN` | Existing dashboard administrator token, at least 32 characters |
| `SENSOR_ENCRYPTION_KEY` | A separately managed Fernet key. Generate once with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and store as a private deployment secret. |
| `SENSOR_ALLOWED_NETWORKS` | Comma-separated approved CIDRs. Use the individual sensor's /32 when possible. Empty denies all sensor connections. |
| `SENSOR_ALLOWED_PORTS` | Optional comma-separated ports, default `8728,8729`. |
| `SENSOR_HOST_ALIASES` | Optional JSON mapping of hostnames to pinned sensor IPs. The IP must also be in the approved networks. |
| `SENSOR_ALLOW_PLAINTEXT_BENCH` | Set to `1` only for trusted, isolated API bench tests. Default denies plaintext API connections. |
| `SENSOR_CA_FILE` | Optional private CA bundle mounted into the dashboard, for certificate-validated API-SSL. The certificate must match the configured host. |

Use the loopback preview or a private HTTPS admin route for credential entry. The phone-facing tunnel route should continue to allow only the existing Shared Drive endpoints. Configuration and encrypted credentials live in `sensors.sqlite3` in the dashboard data directory, separate from the ordinary dashboard ZIP export. To back up sensors, take a consistent SQLite backup of that file and back up the key separately. Restore both together. If the key is lost, replace the credentials through the UI. Do not copy the preview key into a production deployment.

A successful **Run test scan** displays deduplicated readings in **Latest observations**. Use **Archive latest scan** to create a source-labeled snapshot immediately, even when the scheduled collector is disabled. A diagnostic scan stays unarchived until you explicitly archive it.

## Stationary collector

Redeploy the Git stack using `compose.git.yaml` and keep the existing `wireless-data` volume and dashboard port. The stack starts a separate collector process without a published port. It reads sensor settings and writes captures through the shared local data volume. Use a local Docker volume shared by these two containers on the same host.

Set `SENSOR_COLLECTOR_ENABLED=1`, `SENSOR_ALLOWED_NETWORKS` to the sensor's IP with a /32 suffix, and `SENSOR_ENCRYPTION_KEY` to the separately backed-up key. Keep the dashboard admin token configured. For a private issuing CA, place its public PEM in the data volume and set `SENSOR_CA_FILE=/data/sensor-ca.pem` in the stack. Use a certificate whose subject alternative name matches the sensor host as configured in Sensors. If using a DNS name, set `SENSOR_HOST_ALIASES` to a JSON map of that name to the approved IP. Verify API-SSL with **Test connection** before collecting. Regular collection requires API-SSL. The explicit plaintext bench switch only applies to diagnostic calls.

Open **Sensors**, add or edit the sensor and save its credentials. Use **Collect once**, then **Latest observations** to inspect the capture, or **Start or resume** and **Pause collection** to control scheduled polling. Pause allows a scan already in progress to finish. **Archive latest scan** saves an individual capture immediately. Enable **Automatically archive future scans** for new captures. Snapshots can be searched by sensor name. Optional map points represent the configured receiver position. Exported archives include sensor source and measurements for archived captures but exclude the sensor database and credentials.

By default the collector keeps five recent previews per sensor along with pending archive work. Set `SENSOR_PREVIEW_LIMIT` on the collector to change this (1–100). The same limit caps the pending queue before collection pauses for storage recovery. Archived snapshots use the existing archive retention workflow. Back up `sensors.sqlite3` separately with SQLite's backup mechanism if you need sensor configuration or queued captures. Save the encryption key separately.

### Archive counts and receiver history

The dashboard reports observation rows, unique recorded radio/address pairs, and the sum of reported sample counts separately. Repeated uploads can describe overlapping time windows. These totals describe the archive, and a radio address does not confirm a unique physical device. Classification coverage counts saved classifications with known confidence. Visibility counts describe the phone's display decision at export time.

If a previously imported CSV included visibility fields, re-import the same file once to fill missing visibility metadata without adding another snapshot. Older files without the fields stay unavailable. The archive map's **Receiver** filter keeps named MikroTik sources separate from Android exports and earlier imports. Captures from installed MikroTik sensors retain their stable sensor ID and source name in the dashboard archive.

On **Sensors → Latest observations**, the frequency summary counts distinct network observations in the current scan. It does not measure airtime or channel utilization. Select **View** on a reading to see up to 60 archived scans at the same frequency from that receiver, with RSSI, noise floor, and SNR where the MikroTik supplied them. Archive multiple scans of the same signal to build its history.

Open **Visual comparison** and select two phone uploads or sensor snapshots. The overlap bar counts matching recorded radio/address pairs. The comparison also shows observation rows by radio, saved classification categories, sample counts, reception point counts, and RSSI for up to 40 of the strongest shared readings. Rows without an address are counted separately.
