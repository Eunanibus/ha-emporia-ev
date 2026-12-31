# Changelog

<!-- markdownlint-disable MD024 -->

What changed in each release of the Emporia EV Charger integration, newest first.
Home Assistant shows these notes when it offers an update.
Notes for releases before 0.1.6 are on the [releases page](https://github.com/Eunanibus/ha-emporia-ev/releases).

## 0.1.6

### 🐛 Bug fixes

- **Home Assistant asked you to sign in again although your sign-in had not changed.** The Emporia API sometimes rejects a session token that should still be valid. A single rejection raised the re-authentication prompt and stopped all polling until you responded, which left gaps in the charger data. The integration now gets a new token and retries the request once, and only asks you to sign in again if that also fails. ([#5](https://github.com/Eunanibus/ha-emporia-ev/issues/5))
