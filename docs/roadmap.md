# Roadmap

**Last updated:** 2027-01-01

> This roadmap describes intentions, not commitments. Topics, order and scope may change at any time.

Deutsche Fassung: [roadmap.de.md](roadmap.de.md)

The roadmap lists topics, not individual tasks. Delivered changes are listed in the [CHANGELOG](../CHANGELOG.md).

## Now

What is being worked on. Some of it is already built but not yet part of the published code.

- **Maintenance**: Clear handling of faulty workers and stuck check runs, and a maintenance lock that holds new AI runs during updates.
- **GitHub as a Git server**: Besides connecting repositories and syncing issues and milestones, pull requests, merges, AI runs and webhooks will work with GitHub too.
- **Release companion**: A second model reviews every change before the merge; control files always need a human approval.
- **Clear overview**: A tidier user interface and a search field in the header.
- **Documentation per application**: The documentation of an application is written in KIKokon and grows with every change.

## Next

Topics planned after that.

- **Assistant in the user interface**: Helps with setup, settings and concepts and answers questions about using KIKokon.
- **Platform profiles**: Versioned rules and tools per technology with a responsible owner, plus a preview per pull request on OpenShift.
- **Taking over existing applications**: An assistant records an application, imports source code with history and documentation, prepares test stages with generated test data and protects personal data from AI calls.
- **More independent runs**: Automatic runs need a person less often.
- **Permissions per role**: Permissions can be adjusted in the settings.
- **Teams and boards**: Several teams plan on a shared board across applications.
- **Migrating legacy Java web applications**: A guided move of JSF applications to a current application server.
- **Acceptance on OpenShift**: A complete run on a real cluster.

## Later

Topics in the backlog without a fixed slot yet.

- **Multi-tenancy**: Separated tenants with their own configuration, project permissions and audit log.
- **Secure operation**: Encryption of stored credentials with a vetted library and a queue outside the web server.
- **Knowledge hub**: Architecture notes, decision records and guardrails as structured building blocks that people and AI runs can use directly.
- **Context and cost preview**: Before an AI run starts, a dialog shows the selected context, the expected token budget, cost and duration.
- **Activity monitor for internal and external runs**: A shared view of AI runs, CI jobs and hand-offs to external tools, including cost tracking per run.
- **Interface registry**: Central interface repositories whose specifications are linked to projects and passed to AI runs.
- **Governance checklists**: Checklists for project start and approval boards, with AI support and blocking mandatory items.
- **Automated bug-to-fix workflow**: Browser diagnosis of a reported bug, an isolated fix branch with tests, a review screen and verification after the rollout to the test stage.
- **GitOps on container platforms**: Deployments through a configuration repository with pipeline and rollout status reported back.
- **Enterprise integration**: Concepts for connecting low-code and ERP development environments and an IDE connection to KIKokon.
- **Second user-interface language**: English as an additional language of the web interface.
- **Configurable task prefix**: Each project can use its own key for task numbers.

## Ideas / Concepts

Concepts being explored; whether and how they are built is still open.

- **Sending and receiving community contributions**: Contributions from the public repository are taken over in a controlled way, and changes can be offered back to other installations.
