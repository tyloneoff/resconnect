# Bedolaga integration

The integration supports isolated shadow testing, controlled canary environments, maintenance cutover and a dedicated checkout runtime for RES Connect. Each environment uses its own Compose configuration and validation policy.

## Architecture

- Exact upstream versions and commits are recorded in `source-lock.json`. Source verification checks the repository, commit, tag and checkout cleanliness.
- Checkout uses a narrow HTTP API, a dedicated PostgreSQL schema and Caddy route allowlists. The default configuration keeps payment activation disabled.
- A network-isolated gate binds the reviewed policy, source and deployment evidence to immutable runtime artifacts. The API and schema use the verified snapshot.
- Checkout transactions use unique payment references, row locking and idempotent fulfillment. The Remnawave adapter limits changes to owned identities and verifies the protected account boundary.
- Trial fulfillment runs independently of the payment service, with a limited database role and a separate ledger.

## Third-party licensing

The integration pins [Bedolaga](https://github.com/BEDOLAGA-DEV/remnawave-bedolaga-telegram-bot) `v3.65.1` (`ec0a2cdddb0801ca2e8f24179416cf67ad2f364a`), licensed under MIT with the Commons Clause. The clause restricts selling the software or a service whose value comes substantially from its functionality. The project's assessment treats RES Connect as a value-added connectivity service. This assessment is not legal advice.

[Bedolaga Cabinet](https://github.com/BEDOLAGA-DEV/bedolaga-cabinet) `v1.62.0` (`37713d07cffe02c65ae265afdb1091466247cbbf`) is licensed under AGPL-3.0. The project's checkout uses its own frontend. A dedicated source-offer service provides the pinned corresponding-source archive, including upstream license notices.
