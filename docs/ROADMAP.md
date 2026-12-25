# Roadmap

**Last updated:** 2026-12-24

> This roadmap describes intentions, not commitments. Topics, order and scope may change at any time.

Deutsche Fassung: [ROADMAP.de.md](ROADMAP.de.md)

The roadmap lists topics, not individual tasks. Delivered changes are listed in the [CHANGELOG](../CHANGELOG.md).

## Now

Releases currently in progress.

- **Notifications**: Stops of the automatic run, failed checks and pending approvals reach the team by e-mail, webhook or web push to the phone, with a delivery log in the settings.
- **Safeguards for AI runs and incidents**: Guardrails keep AI runs on the worker to their own task; together with the incident view, anything beyond that becomes visible and can be turned into a follow-up task.
- **Vendor-neutral service desk connection**: Any ticket system can hand over incidents through a generic webhook, without a vendor-specific adapter in the public code.
- **Overview and dashboard**: Status cards for automation, AI runs, queue and releases, plus a central list of all automatic runs.
- **Public release preparation**: Community files in English, architecture decision records, this roadmap and a first public release.
- **Security findings at a glance**: The vulnerability view also shows medium and low findings from the CI audit and the software bill of materials per project and application.
- **Usability on small screens**: A review of phone-sized layouts and non-functional controls as the basis for a joint overhaul.
- **Better context for AI implementation**: A default skill for tasks without one, and comments can optionally be passed to the AI as additional context.
- **Taking over existing applications**: An assistant records an existing application, imports its source code with history, creates the repository and prepares test stages with generated test data.
- **Migrating legacy Java web applications**: Build profiles for existing application servers, migration analysis, automated namespace migration as a separate pull request and characterisation tests before and after.
- **Database and container stages**: Database migrations, pre-checks and clear error messages for database deployments, plus safer defaults for container stages.
- **Worker check environment**: Checks on the worker run with the installed packages and survive a restart of the worker agent.

## Next

Topics planned after the current releases.

- **Platform profiles and platform owner**: Versioned platform profiles with a responsible owner, checkable rules in open formats, a process for exceptions, tool images per profile and migration paths between profile versions.
- **Monitoring and repair CLI**: A watchdog detects outages early, and operators can fix them with documented, logged console commands until the web interface works again.
- **Meetings and situation briefings**: Team and customer meetings as well as situation briefings become their own thread types; tasks can be derived from them, and briefings record the affected applications step by step.
- **Teams and boards**: Several teams with Scrum iterations or Kanban flow and WIP limits plan on a shared board across applications.
- **Feedback from managed applications**: An embeddable widget lets users and testers report bugs and suggestions directly from an application, including page, stage and version, for triage by the product owner.
- **Approvals in the inbox**: The inbox also collects everything that is waiting for a person: open reviews, AI questions and approval gates, with direct approval.

## Later

Topics in the backlog without a fixed slot yet.

- **Multi-tenancy and access control**: Separated tenants with their own roles, project permissions, configuration and audit log, and sign-in via single sign-on instead of the local user switcher.
- **Knowledge hub**: Architecture notes, decision records and guardrails as structured building blocks that people and AI runs can use directly.
- **Context and cost preview**: Before an AI run starts, a dialog shows the selected context, the expected token budget, cost and duration.
- **Activity monitor for internal and external runs**: A shared view of AI runs, CI jobs and hand-offs to external tools, including cost tracking per run.
- **Interface registry**: Central interface repositories whose specifications are linked to projects and passed to AI runs.
- **Governance checklists**: Checklists for project start and approval boards, with AI support and blocking mandatory items.
- **Automated bug-to-fix workflow**: Browser diagnosis of a reported bug, an isolated fix branch with tests, a review screen and verification after the rollout to the test stage.
- **GitOps on container platforms**: Deployments through a configuration repository, pipeline and rollout status reported back, and readiness for container platforms with PostgreSQL.
- **Enterprise integration**: Concepts for connecting low-code and ERP development environments and an IDE connection to KIKokon.
- **Second user-interface language**: English as an additional language of the web interface.
- **Configurable task prefix**: Each project can use its own key for task numbers.

## Ideas / Concepts

Concepts being explored; whether and how they are built is still open.

- **Sending and receiving community contributions**: Contributions from the public repository are taken over in a controlled way, and changes can be offered back to other installations.
