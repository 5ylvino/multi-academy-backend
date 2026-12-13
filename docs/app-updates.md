# Mobile app updates (over the air, self-hosted)

The mobile app gets JavaScript, text and image changes without a store release. This API serves
them under the [Expo Updates protocol](https://docs.expo.dev/technical-specs/expo-updates-1/), so
there is no EAS Update and no per-update cost. Native changes (a new native module, a permission,
an SDK upgrade, the app icon) still need a new store build.

## How it fits together

1. A merge to `main` in the mobile repository runs its **Publish app update** workflow. CI
   exports the bundle for Android and iOS, signs each manifest with the app's private key (a
   GitHub secret), uploads the files this server doesn't have yet, then posts the manifest.
2. This server checks the signature against the app's certificate before storing anything, and
   stores the manifest exactly as signed. It never holds the private key.
3. On launch, the app asks `GET /api/v1/app-updates/manifest` for its platform and runtime
   version (the app's version, e.g. `1.0.0`). It downloads the files it lacks from
   `GET /api/v1/app-updates/assets/{sha256}` and runs the update on the next launch. Phones
   refuse a manifest whose signature doesn't match the certificate built into the app.
4. A rollback is a signed `rollBackToEmbedded` directive: phones go back to the code they were
   installed with. Publishing again moves them forward. The newest publish for a platform and
   runtime version always wins.

So a leaked publish token can upload files but can't make phones run them, and neither can
someone who breaks into the server.

## Endpoints

| Method | Path | Who | What |
| --- | --- | --- | --- |
| GET | `/api/v1/app-updates/manifest` | public (the app) | The newest manifest or rollback (multipart, protocol 1); 204 when there's none or the phone has it |
| GET | `/api/v1/app-updates/assets/{sha256}` | public (the app) | One file of an update; cached for a year |
| POST | `/api/v1/app-updates/assets/check` | publish token | Which of these file hashes the server lacks |
| PUT | `/api/v1/app-updates/assets/{sha256}` | publish token | Upload one file (raw body, up to 50 MB); the hash is checked |
| POST | `/api/v1/app-updates` | publish token | Publish a signed manifest (`kind: update`) or rollback (`kind: rollback`) |
| GET | `/api/v1/app-updates` | publish token | Recent publishes, newest first |

The publish token goes in `Authorization: Bearer <token>`. Wrong tokens are rate limited per IP.
Every publish is in the audit trail (`app_updates.update_published`, `app_updates.rollback_published`).

## Setting it up

1. **Make the signing key and certificate** in the mobile repository (once, on your machine):

   ```sh
   npx expo-updates codesigning:generate \
     --key-output-directory ../ma-sms-keys \
     --certificate-output-directory certs \
     --certificate-validity-duration-years 10 \
     --certificate-common-name "MA-SMS"
   ```

   Commit `certs/certificate.pem` (public). Keep `../ma-sms-keys/private-key.pem` out of git:
   it goes in the mobile repository's GitHub secret `MASMS_UPDATES_PRIVATE_KEY`, and a copy in
   your password manager.
2. **Make a publish token**: `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
3. **On the server**, set and restart the API:
   - `MASMS_APP_UPDATES_CERTIFICATE_PEM`: the contents of `certs/certificate.pem` (multi-line,
     `\n`-escaped, or base64 of the file).
   - `MASMS_APP_UPDATES_PUBLISH_TOKEN`: the token (32+ characters).
   Publishing answers `403 updates_not_set_up` until both are set. Phones can always read.
4. **In the mobile repository's GitHub secrets**: `MASMS_UPDATES_PRIVATE_KEY`,
   `MASMS_UPDATES_PUBLISH_TOKEN` (the same token), `EXPO_PUBLIC_API_URL` and
   `EXPO_PUBLIC_WEB_URL`. The mobile repository's README has the details.

## Checking it

- `curl -i -H 'expo-protocol-version: 1' -H 'expo-platform: android' -H 'expo-runtime-version: 1.0.0' https://<api>/api/v1/app-updates/manifest`
  answers 204 before the first publish and 200 with a `multipart/mixed` body after.
- `curl -H "Authorization: Bearer $TOKEN" https://<api>/api/v1/app-updates` lists publishes.

## Rotating

- **Publish token**: set a new one on the server and in the GitHub secret. Nothing on phones
  changes.
- **Signing key**: phones only trust the certificate they were built with, so a new key needs a
  new store build carrying the new certificate. Set the new certificate on the server only once
  that build is out, and publish to the new runtime version from then on. If the private key
  leaks, do this at once: until then, someone holding the key **and** the publish token could
  push code.

## Storage

Files are stored in the object store under `app-updates/<sha256>` and never change, so a file
shared by many updates is stored once. Manifests are rows in `app_updates`; nothing is deleted.
