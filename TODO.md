# TODO — big issues

Found during the code review on 2026-12-21. Ordered roughly by priority.

## 1. Production database committed to git
- `prolab@176.126.167.20` in the project root is a SQLite database (~2.8 MB), added in commit `00bab93`.
- It most likely contains real client names and phone numbers.
- [ ] `git rm --cached` it and add it to `.gitignore`.
- [ ] If the repo was ever pushed, rewrite history (`git filter-repo`) and force-push.

## 2. Clients API has no authentication
- `/api/v1/clients/` (`cargo/views.py`, `ClientModelViewSet`) uses DRF defaults (`AllowAny`).
- Anyone can list, edit or delete all clients and their phone numbers.
- The bot no longer uses the API (it talks to Django through the ORM), so the API can be locked down
  or removed without affecting the bot.
- [ ] Decide: remove the API, or keep it behind token auth (e.g. DRF `TokenAuthentication`) / `IsAdminUser`.
- [ ] Same for `/api/v1/otp/send/` and `/api/v1/otp/verify/`. They are rate-limited
      (60 s cooldown, 5 codes/hour, 5 wrong tries per code), but anyone can still trigger WhatsApp codes
      to registered numbers.

## 3. Client codes can collide (two sources of truth)
- The bot generates codes as `2900 + rows in bot/users.db` (`complete_registration` in `bot/appp.py`).
- If `users.db` is lost or a row is deleted, codes repeat. Django rejects the duplicate `code`, and that user
  gets the same code on every retry, so they can never register.
- The bot's `users.db` and Django's `Client` table can drift apart.
- [x] 2026-12-21: hit in production (code 3516 already existed, every registration failed). The bot now uses
      `max(numeric codes in Django, numeric codes in users.db, 2900) + 1` and retries up to 5 times on a
      collision (`next_client_code` in `bot/appp.py`).
- [ ] Move code generation into Django (model method / DB sequence) so the admin and the bot share one rule.
- [ ] Keep `users.db` separate, but treat Django's `Client` as the source of truth for name/phone/code.

## 4. Old secrets in git history
- The old `.env.example` contained a real-looking `GREEN_API_TOKEN` and a Django `SECRET_KEY`.
- Until 2026-12-21 the bot also sent its Telegram token to the Django API as the `Authorization` header.
- [ ] Rotate the GreenAPI token and `SECRET_KEY` if they were real.
- [ ] Optionally rotate the Telegram bot token.

## 5. Batch import ignores client codes
- `ClientBatchImport.save()` (`cargo/models.py`) parses the code from each line but never saves it,
  so imported clients have no code.
- The admin message always says "успешно" even when nothing was created.
- [ ] Decide what happens when a code already belongs to another client, then save `code`.
- [ ] Show created/existing counts in the admin message.

## 6. WhatsApp is sent synchronously on save
- `post_save` on `Load` (`cargo/signals.py`) calls GreenAPI inside the admin request.
- Any later edit of an unsent load triggers another send attempt.
- [ ] Move sending to a background task (Celery / django-q / a cron command), or send only on an explicit action.

## 7. Smaller items
- [ ] `bot/el-cargo-bot.service` runs as `root`; use a dedicated user.
- [ ] Make sure the server `.env` has `DEBUG="false"`.
- [ ] `ADMIN_USER_IDS` in `.env` is never used.
- [x] The "Канал" message now links to https://t.me/elcargotestbot (`CHANNEL_URL` in `bot/appp.py`).
      Replace it with the real channel link when the test link is no longer needed.
