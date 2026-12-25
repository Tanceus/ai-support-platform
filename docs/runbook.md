# Runbook

## First look

1. `docker compose --profile app ps` shows which containers are unhealthy.
2. Grafana (port 3100) has two dashboards: Operations, and AI and integrations.
3. Every error message in the app shows a request ID. Search for it in the logs and in the audit log:

   ```bash
   docker compose --profile app logs api worker | grep <request-id>
   ```

## Alerts

| Alert | What customers notice | What to do |
|---|---|---|
| ServiceDown | The app or the AI does not respond | Read the container's log. Restarting is safe: accepted messages are stored, and unfinished work starts again within 45 seconds. |
| ApiErrors | Error messages | Check PostgreSQL first. Redis being down slows live updates but causes no errors. |
| CustomersWaitForTheAI | Slow replies | Compare model call time and search time in the AI dashboard. If jobs are waiting, start another worker. |
| QueueIsBehind | Slow replies, late refunds | Start another worker. Check for a large document import. |
| JobsNeedAttention | Depends on the job | See "Dead jobs". |
| ModelErrors | Conversations go to the team | Check the provider's status page and the budget. Nothing is lost; the team needs capacity. |
| ExternalSystemDown | The AI says it can't check orders | Contact the owner of that system. Calls start again on their own. |
| ManyRefusedToolCalls | Nothing | Look in the audit log for `tool.` with outcome "denied". Suspend the customer's account if it is an attack. |

## Dead jobs

A job is dead after its last attempt failed. The user already knows: the document shows as failed, the conversation went to a person, or the refund shows as failed.

```bash
docker compose exec postgres psql -U postgres support -c "SELECT id, tenant_id, kind, last_error, attempts FROM jobs WHERE status = 'dead'"
```

Retry through the app: upload the document again, or use "Try again" on the refund or "Sync again" on the ticket. A refund is never paid twice, because the order system is asked first whether it exists.

## Stopping the AI

In Settings, set the daily AI budget to 0. New messages then go straight to the team. To stop only one ability, such as refund requests, switch off that tool.

## Backup and restore

| Script | What it does |
|---|---|
| `bash deploy/backup/backup.sh` | Saves the database and the files |
| `bash deploy/backup/verify.sh <folder>` | Restores into a separate database, compares the counts, and changes nothing |
| `bash deploy/backup/restore.sh <folder> --replace-everything` | Replaces all current data |

The server configuration makes a backup every night at 02:15 UTC and keeps it for 14 days, so up to 24 hours of data can be lost. Copy the backups to another place; on the same server they do not protect against losing the server. Backups contain personal data and are not encrypted by the scripts.

## Changing secrets

- **Token signing key:** put a new pair in front in `APP_JWT_KEYS`, restart the API, and remove the old pair after 15 minutes. Nobody is signed out.
- **Database passwords:** change them in `.env` and start the `app` profile again. The migration step sets the new passwords.

## Updating

Back up, then run the start command again with `--build`. Migrations run before the new version starts. They only add things, so going back to the previous image is possible without restoring data.
