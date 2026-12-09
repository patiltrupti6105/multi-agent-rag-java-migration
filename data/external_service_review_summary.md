# External-Service Dependency Review

## Scope and method

Reviewed all 41 repositories listed in `experiment_candidates.csv` at their
recorded `base_commit` values. Inspected Maven and application configuration,
Java sources, test sources/fixtures, and relevant workflows/scripts. No tests
were run, no live external services were contacted, and no repository source
or configuration was changed. The detailed findings, evidence, and
recommendations are in [`external_service_review.csv`](./external_service_review.csv).

## Summary

| Measure | Repositories |
| --- | ---: |
| Total reviewed | 41 |
| No external-service indicators identified | 23 |
| Optional/mocked or local test integrations | 11 |
| Runtime integrations that do not appear necessary for the standard tests | 10 |
| Test paths requiring external infrastructure | 1 |
| Repositories requiring further investigation | 7 |
| Confirmed blockers | 0 |

These categories overlap. For example, an application may use a cloud service
at runtime while its tests mock the client. The one test-infrastructure
requirement is Docker/Testcontainers for the npm proxy integration-test path;
no repository was confirmed to require a live third-party API, cloud account,
or remote database to run its standard tests.

## Repositories with no external-service indicators

`0x100/n-loops`, `0xShamil/java-xid`, `3redronin/mu-server`,
`alex-carvalho/clean-code`, `antkorwin/xsync`, `apache/datasketches-pig`,
`apache/sling-org-apache-sling-models-impl`,
`apache/sling-org-apache-sling-servlets-resolver`,
`apereo/cas-server-security-filter`, `artipie/cocoa-adapter`,
`artipie/vertx-server`, `ArtyomPanfutov/loan-amortization-calculator`,
`asahaf/javacron`, `assertj/assertj-guava`, `aws/event-ruler`,
`awslabs/aws-eventstream-java`, `ayaanqui/expression-resolver`,
`BastiaanJansen/jwt-java`, `Bernardo-MG/dice-notation-java`,
`Bernardo-MG/maven-site-fixer`, `bigdream96/chess-game`,
`biocryst/biozernike`, and `bjansen/swagger-schema-validator`.

`3redronin/mu-server` has only local/self-hosted HTTP(S) test infrastructure in
the inspected pinned source, but its available working checkout is at a
different commit and has extensive tracked deletions. It is therefore marked
`review_required` until a clean checkout at the recorded commit is prepared.

## Optional/mocked or local test integrations

The 11 repositories are `alexanderaugusto/social-network-api`,
`alexxiyang/shiro-redis`, `anthonyraymond/joal`,
`apache/sling-org-apache-sling-testing-clients`,
`arielsegura/raml-java-mock-server`, `arteam/embedded-http-server`,
`artipie/npm-proxy-adapter`, `aws/personalize-kafka-connector`,
`awslabs/amazon-sqs-java-extended-client-lib`,
`awslabs/payload-offloading-java-common-lib-for-aws`, and
`babyblue94520/buffer-id`.

Notable local substitutes include H2 for PostgreSQL/MySQL test configurations,
mocked Redis/AWS clients, embedded HTTP servers, and the npm proxy's local
HTTP/registry fixtures. The shiro-redis integration tests under
`src/integration-test` use Redis at `127.0.0.1:6379` if that separate suite is
explicitly run; the standard unit tests use mocks.

## Runtime-only dependencies

Runtime integration indicators were found in `52North/wps-client-lib`
(caller-supplied WPS endpoints), `alexanderaugusto/social-network-api`
(production PostgreSQL and Cloudinary), `alexxiyang/shiro-redis` (Redis),
`anthonyraymond/joal` (trackers and public-IP providers),
`apache/sling-org-apache-sling-testing-clients` (caller-supplied Sling
servers), `artipie/npm-proxy-adapter` (configured upstream npm registry),
`aws/personalize-kafka-connector` (AWS Personalize and Kafka Connect),
`awslabs/amazon-sqs-java-extended-client-lib` (SQS and optional S3 payload
storage), `awslabs/payload-offloading-java-common-lib-for-aws` (S3), and
`babyblue94520/buffer-id` (MySQL through an injected `DataSource`).

These integrations do not by themselves make a repository unsuitable. Where
tests use local substitutes, keep the experiment on those test paths and avoid
real service credentials or endpoints.

## Test infrastructure, review items, and blockers

- **Test infrastructure:** `artipie/npm-proxy-adapter` uses Testcontainers
  for Node and Verdaccio in its integration-test path. Docker must be
  available for that path; image tags include `node:latest`, so pin/cache
  versions for repeatability. Its ordinary local HTTP unit fixture does not
  need the public npm registry.
- **Further investigation (7):** `3redronin/mu-server` (checkout does not
  match the pinned commit); `52North/wps-client-lib`, `Alipsa/spreadsheets`,
  `anthonyraymond/joal`, `apache/datasketches-vector`, and
  `appreciated/grid-layout` (non-default Maven artifact/plugin repositories
  should be verified or mirrored); and `artipie/npm-proxy-adapter` (Docker
  and mutable integration-test image tags).
- **Confirmed blockers:** none. Repository availability and Docker execution
  were not tested, so configured-but-unverified services are not marked as
  blockers.

## Recommended repositories

From the external-service reproducibility perspective, the 34 repositories
whose findings are `pass` are recommended, subject to the project's other
Java 8 and dataset-selection criteria:

`0x100/n-loops`, `0xShamil/java-xid`, `alex-carvalho/clean-code`,
`alexanderaugusto/social-network-api`, `alexxiyang/shiro-redis`,
`antkorwin/xsync`, `apache/commons-ognl`, `apache/datasketches-pig`,
`apache/sling-org-apache-sling-models-impl`,
`apache/sling-org-apache-sling-servlets-resolver`,
`apache/sling-org-apache-sling-testing-clients`,
`apereo/cas-server-security-filter`,
`arielsegura/raml-java-mock-server`, `arteam/embedded-http-server`,
`artipie/cargo-adapter`, `artipie/cocoa-adapter`, `artipie/vertx-server`,
`asahaf/javacron`, `ascheman/ansible-inventory-java`,
`assertj/assertj-guava`, `aws/event-ruler`,
`aws/personalize-kafka-connector`,
`awslabs/amazon-sqs-java-extended-client-lib`,
`awslabs/aws-eventstream-java`,
`awslabs/payload-offloading-java-common-lib-for-aws`,
`ayaanqui/expression-resolver`, `babyblue94520/buffer-id`,
`BastiaanJansen/jwt-java`, `Bernardo-MG/dice-notation-java`,
`Bernardo-MG/maven-site-fixer`, `bigdream96/chess-game`,
`biocryst/biozernike`, `bjansen/swagger-schema-validator`, and
`ArtyomPanfutov/loan-amortization-calculator`.

Hold the seven `review_required` repositories above until their build
repositories, container setup, or pinned checkout state is verified. This is
a reproducibility recommendation, not a rejection of those projects.
