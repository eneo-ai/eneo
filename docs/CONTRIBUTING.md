# Contributing to Eneo

Welcome to the Eneo community! This guide provides everything needed to contribute to the democratic AI platform for the public sector.

Anyone with a GitHub account can contribute: you do not need to belong to a team or an organisation. This file is the developer guide. Two companion pages on the documentation site follow the same steps:

- **[Contributing to Eneo](https://docs.eneo.ai/contributing)**: every way to contribute, how to create an issue, and the contribution steps with best practices.
- **[Governance and Roles](https://docs.eneo.ai/dev/contributing/governance)**: Core Maintainers and Collaborators, protected branches, releases, and an FAQ.

---

## 🌟 Our Mission

Eneo embodies the principle that **"Generative AI must not be a technology for the few, but a technology for everyone."** Contributors help build a platform that serves public sector organizations worldwide while maintaining democratic governance and open source principles.

---

## 🚀 Quick Start for Contributors

### 1. Start With an Issue

Every contribution starts with a GitHub issue, before any code is written. Search the [existing issues](https://github.com/eneo-ai/eneo/issues?q=is%3Aissue), open and closed, first. If nothing matches, choose a template under [**Issues → New issue**](https://github.com/eneo-ai/eneo/issues/new/choose):

- **Bug Report** for something that does not work as expected
- **Feature Request** for a new capability or an improvement
- **Finding** for a risk, problem or idea that is not yet a clear bug or feature

**Epic** and **Development task** are planning templates for scheduled roadmap work. Blank issues are turned off.

Comment on the issue and wait for a maintainer to confirm your approach before you start work: it avoids work that cannot be accepted. Link the issue in your pull request. New issues are labelled from their template and Area and added to the Eneo GitHub Project, where maintainers triage them.

> **Issues are public.** Do not include personal data, credentials, internal hostnames or user content. Report vulnerabilities privately, as described in [Vulnerability Reporting](#vulnerability-reporting).

### 2. Fork and Set Up the Development Environment

**Prerequisites:**
- Docker and VS Code with Dev Containers extension
- Git configured with your identity

Developers at a partner organisation who work on the same branches set up a
[shared fork](#working-as-a-team-at-a-partner-organisation) first and clone
that instead of a personal fork.

**Setup Steps:**
```bash
# Fork on GitHub (https://github.com/eneo-ai/eneo/fork), then clone your fork
git clone https://github.com/YOUR_USERNAME/eneo.git
cd eneo

# Track the main repository so you can branch from its develop
git remote add upstream https://github.com/eneo-ai/eneo.git

# Open in VS Code
code .

# When prompted, click "Reopen in Container"
# Wait for devcontainer setup (2-3 minutes first time)

# Configure environment
cp -n backend/.env.template backend/.env
cp -n frontend/apps/web-next/.env.example frontend/apps/web-next/.env.local
# In backend/.env set BROWSER_SESSION_ENABLED=true, PUBLIC_ORIGIN=http://localhost:3101
# and WIDGET_LOADER_DIR=../frontend/packages/widget-loader for local development

# Initialize database
cd backend && uv run python init_db.py

# Start development servers (3 terminals)
cd backend && uv run start              # Terminal 1
cd frontend && bun run dev                 # Terminal 2
cd backend && uv run worker             # Terminal 3
```

**Already have a clone of `eneo-ai/eneo`?**

You do not need to clone again. Without write access, a push to
`eneo-ai/eneo` is refused with 403, so point `origin` at your fork and keep
the main repository as `upstream`:

```bash
# With the GitHub CLI: creates a fork in your personal account if you have
# none, makes it origin and renames the existing remote to upstream
gh repo fork --remote

# Or by hand, after forking on GitHub
git remote rename origin upstream
git remote add origin https://github.com/YOUR_USERNAME/eneo.git

# Push your branch to the fork
git push -u origin feature/your-feature-name
```

When you work alone, fork to your personal account. GitHub offers **Allow
edits and access to secrets by maintainers** only for forks owned by a user
account, and it lets a maintainer push a small fix to your pull request.

#### Working as a team at a partner organisation

When several developers at your organisation work on the same branches, use
one shared fork in your organisation's GitHub account instead of a fork each.
Someone who can create repositories in your organisation forks `eneo-ai/eneo`
into it once and gives your developers write access to that fork:

```bash
gh repo fork eneo-ai/eneo --org YOUR_ORG --clone=false
```

Each developer then uses the shared fork as `origin` and the main repository
as `upstream`. In a new clone:

```bash
git clone https://github.com/YOUR_ORG/eneo.git
cd eneo
git remote add upstream https://github.com/eneo-ai/eneo.git
```

Or in an existing clone of `eneo-ai/eneo`:

```bash
git remote rename origin upstream
git remote add origin https://github.com/YOUR_ORG/eneo.git
```

Branches still start from `upstream/develop`, and pull requests go from the
shared fork into `eneo-ai/eneo` with the same checks, review and merge as from
a personal fork. Maintainers cannot push to a branch in an organisation's fork,
so they suggest changes in the review instead, unless your organisation gives
them access to the fork.

**Browser calls from the dev server**

React runs at `http://localhost:3101`. Vite proxies browser calls to FastAPI.
See [React setup](../frontend/apps/web-next/README.md#vite-dev-server).
For Svelte maintenance, `bun run dev:svelte` starts the app on
`http://localhost:3000`. It calls the backend on
`http://localhost:8123`, another origin. The backend accepts a page on
`localhost`, `127.0.0.1` or `[::1]` only with `ENVIRONMENT=development`, which
`backend/.env.template` sets. A `backend/.env` copied from an older template
lacks it: add the line and restart the backend, or the browser's calls fail with
`400 disallowed_cors_origin`. To run the backend in another mode against a
local frontend, add `http://localhost:*` (any port) to your tenant's allowed
origins, as in
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#browser-calls-from-another-origin-are-refused-with-disallowed_cors_origin).

**Optional: object storage locally**

Eneo stores file bytes in PostgreSQL by default, which is all most work needs.
To exercise the S3-compatible path instead, start the bundled SeaweedFS service
from the `object-content` Compose profile. It is off by default because the
image is built from upstream source, so the first start takes a few minutes.

```bash
docker compose -p eneo_devcontainer -f .devcontainer/docker-compose.yml \
  --profile object-content up -d object-content
```

To have VS Code bring it up together with the rest of the devcontainer, create
`.devcontainer/.env` (gitignored, so it stays a per-developer choice) with:

```
COMPOSE_PROFILES=object-content
```

Compose loads that file automatically because the devcontainer's project
directory is `.devcontainer/`. Rebuild or reopen the container to apply it.

Then connect it on the admin **File storage** page (`/admin/storage`). That page
is read-only unless one of your roles carries the **Storage** permission. Roles
that already have **Admin** were granted it automatically, and new tenants get
it from the predefined-role seed, so the tenant owner account you develop with
normally has it. If the page is read-only, add the Storage permission to your
role under **Admin > Roles**.

Use these values in the connection dialog. They match the Compose defaults; the
devcontainer already permits plain HTTP, generates a development
`ENCRYPTION_KEY`, and prints these values on start while the service runs:

| Field | Value |
| --- | --- |
| S3 endpoint | `http://object-content:8333` |
| Bucket | `eneo-object-content-dev` |
| Region for signing | `local` |
| Access key ID | `eneo-dev-object-content` |
| Secret access key | `local-development-only-secret` |
| Bucket addressing | `Bucket in the URL path` (the default) |

Leave `OBJECT_CONTENT_ENDPOINT_URL`, `OBJECT_CONTENT_REGION`,
`OBJECT_CONTENT_BUCKET`, `OBJECT_CONTENT_ACCESS_KEY_ID`,
`OBJECT_CONTENT_SECRET_ACCESS_KEY`, `OBJECT_CONTENT_DEPLOYMENT_ID`, and
`OBJECT_CONTENT_ADDRESSING_STYLE` unset. Setting any one of them switches Eneo
to the operator-managed connection instead, and the admin dialog stops being the
authority. See [docs/deployment/OBJECT_CONTENT.md](deployment/OBJECT_CONTENT.md)
for the operator-managed path and for connecting an external endpoint.

### 3. Branch From the Latest `develop`

```bash
# Start every branch from the main repository's develop
git fetch upstream
git switch -c feature/your-feature-name upstream/develop

# Install local hooks once per clone
pre-commit install --install-hooks --hook-type pre-commit --hook-type commit-msg --hook-type pre-push
```

Use a prefix that describes the work, as listed under [Branch Naming](#branch-strategy); CI rejects a branch without an allowed prefix. The hooks run formatting, commit message and pre-push checks locally, so problems show up before CI.

### 4. Make and Test Your Change

```bash
# Run the tests for what you changed
(cd backend && uv run pytest)
(cd frontend && bun run test)

# Commit in small steps using Conventional Commits
git add <files>
git commit -m "feat(assistants): add system prompt validation"

# Push to your fork
git push -u origin feature/your-feature-name
```

Update tests and documentation in the same pull request when behaviour changes; see [Documentation Standards](#-documentation-standards). For a WIP push or a CI rerun where local hooks are not useful, use `git push --no-verify`. Do not use it to bypass a real failure before opening or merging a PR.

### 5. Open a Pull Request Against `develop`

Open a pull request from your fork into `eneo-ai/eneo`'s `develop` branch and fill in the [pull request template](../.github/pull_request_template.md):

- Write the title as a Conventional Commit, for example `fix(spaces): resolve permission check bug`. A pull request with several commits lands with its title as the commit title on `develop`; one with a single commit uses that commit's message, so write both the same way.
- Link the issue under **Planning** with `Fixes #123`.
- Fill in **Changes**, **Why**, **User-facing** and **Testing**, plus **Accessibility** for UI changes.
- From a personal fork, leave **Allow edits and access to secrets by maintainers** ticked so a maintainer can push a small fix for you. It also lets maintainers edit your fork's workflows, so do not tick it if you have added secrets to your fork.
- Open it as a **draft** if you want early feedback on the direction.

### 6. Checks, Review and Merge

- Four checks must pass: `CI / CI`, `Dependency Review / Dependency Review`, `PR label policy / PR labels` and `PR user-facing notes / User-facing section`. The last one runs again when you edit the description. For contributors outside the `eneo-ai` organisation, and after a push from someone outside it, a maintainer approves the CI, Dependency Review and User-facing workflow runs before they start; PR labels runs straight away.
- If you have Triage access or higher, add the labels yourself. Otherwise a maintainer adds them during review and the PR label check turns green. A ready pull request into `develop` that closes no issue gets `needs:task-link`; add a closing reference such as `Fixes #123` to the description.
- A member of `@eneo-ai/core-maintainers` reviews the pull request. Answer comments with new commits on the same branch rather than force-pushing, and resolve every conversation.
- When the change is ready, the Core Maintainer approves it and chooses **Merge when ready**. The pull request enters the merge queue as soon as the checks are green, and the queue tests it against the latest `develop` and squash-merges it. You only need to update your branch if GitHub reports a conflict.
- If you push new commits after that, GitHub cancels **Merge when ready** and a Core Maintainer looks at the change again.

Core Maintainers is the only team with write access, so contributors always work from a fork: their own, or a [shared fork in their organisation](#working-as-a-team-at-a-partner-organisation). See [Governance and Roles](https://docs.eneo.ai/dev/contributing/governance).

**For Core Maintainers:** agree on the change as a team, then choose **Merge when ready** on your own pull request. It enters the merge queue when the checks are green; no formal approval from a colleague is required on `develop`, but ask for a written review when a change is large or risky. `gh pr merge` cannot add a pull request to the queue while the repository setting **Allow auto-merge** is off, also when the checks are green, so use the button. There is no bypass, so every ordinary pull request into `develop` passes the required checks and the merge queue. Pull requests into `release/*` and `main` need one approval from someone with write access other than its author, normally another Core Maintainer, or a recorded bypass by a Core Maintainer when none is available.

---

## 📏 Contribution Standards and Requirements

All contributions must align with Eneo's mission to provide democratic AI for the public sector. Review these requirements before submitting a PR.

### Generic Functionality Requirement

PRs must introduce generic functions useful for all platform users.

**Focus on:**
- Solving common problems across organizations
- Features that benefit the entire user base
- Improvements to core platform capabilities

**Avoid:**
- Municipality-specific features
- Company-specific integrations
- Custom workflows for individual organizations

### Design System Compliance

All UI contributions must follow Eneo's established design system.

**Requirements:**
- Use existing components and patterns
- Maintain consistent color scheme, typography, and spacing
- Follow the component library guidelines
- No custom styling that deviates from platform standards

> 📐 **Note**: A comprehensive design system in Figma is coming soon. Until then, follow existing UI patterns in the codebase and use the established component library.

### Platform Integrity

No PR may compromise existing functionality.

**Testing Requirements:**
- Include unit tests for new behavior
- Add integration tests for new features
- Test for regressions in related features
- Verify no breaking changes to existing APIs

### Examples of Acceptable vs Unacceptable Contributions

**✅ Good Contributions:**
- "Add support for Gemini AI models" - Benefits all users
- "Improve vector search performance" - Universal improvement
- "Add accessibility features for screen readers" - Platform-wide enhancement
- "Implement batch processing for documents" - General capability

**❌ Unacceptable Contributions:**
- "Add custom branding for Municipality X" - Too specific
- "Implement Company Y's approval workflow" - Organization-specific
- "Change color scheme to match our brand" - Violates design system
- "Add hard-coded integration with our internal system" - Not generic

### Submission Checklist

Before submitting your PR, ensure:
- [ ] Feature is generic and benefits all users
- [ ] UI follows existing design patterns
- [ ] All tests pass with adequate coverage
- [ ] No breaking changes introduced
- [ ] Documentation updated accordingly
- [ ] PR description clearly explains the universal benefit

---

## 🏗️ Understanding the Architecture

Eneo follows **Domain-Driven Design** with clear separation of concerns. Understanding this architecture is essential for effective contributions.

### Backend Domain Structure

<details>
<summary>📁 Click to view domain organization</summary>

```
backend/src/eneo/
├── assistants/           # AI Assistant Management
│   ├── api/             # FastAPI endpoints
│   ├── assistant.py     # Domain entity
│   ├── assistant_repo.py # Data access
│   ├── assistant_service.py # Business logic
│   └── assistant_factory.py # Object creation
├── spaces/              # Collaborative Workspaces
├── users/               # User Management
├── completion_models/   # AI Model Integration
├── sessions/            # Conversation Management
└── authentication/     # Security and Access Control
```

**Domain Pattern:**
Each domain follows a consistent 4-layer architecture:
1. **API Layer**: HTTP request/response handling
2. **Application Layer**: Business use cases
3. **Domain Layer**: Core business logic
4. **Infrastructure Layer**: Database and external services

</details>

### Frontend Architecture

Implement new features and improvements in [React with Astryx](../frontend/apps/web-next/AGENTS.md).
The [frontend policy](../AGENTS.md#frontend-development) limits Svelte work to maintenance.

```
frontend/
├── apps/web-next/       # React and Vite
├── apps/web/            # SvelteKit maintenance
├── packages/            # Shared packages
│   ├── eneo-js/         # API client
│   └── ui/              # Svelte UI package
└── package.json         # Workspace commands
```

---

## 💻 Development Standards

### Optional project skills for Codex and Claude Code

The checkout includes four skills for contributors. Ask in English or Swedish,
or select a skill explicitly with `$eneo-testing` in Codex or `/eneo-testing`
in Claude Code. Use the full project name if a personal skill has a similar
description.

| Skill | English example | Swedish example |
| --- | --- | --- |
| [eneo-engineering-quality](../.agents/skills/eneo-engineering-quality/SKILL.md) | Does this retry fix the underlying failure or just hide it? | Löser våra extra försök grundproblemet eller döljer vi bara felet? |
| [eneo-architecture](../.agents/skills/eneo-architecture/SKILL.md) | Which layer should own the rule both clients use? | Två klienter fattar samma beslut. Var hör den regeln hemma? |
| [eneo-testing](../.agents/skills/eneo-testing/SKILL.md) | What would you test if an older save finishes last? | Vilka testfall behövs om en äldre sparning blir klar sist? |
| [eneo-pr-workflow](../.agents/skills/eneo-pr-workflow/SKILL.md) | Which PRs in this stack need a backport? | Vilka PR:er i stacken behöver följa med till releasegrenen? |

To check automatic selection, start a fresh session per question in each
client. Send only the question, without the skill name. In the tool history,
look for Codex reading the matching `SKILL.md` body or Claude Code invoking
`Skill` and receiving its instructions. Also try an unrelated request such as
translating a button label. None of these project skills should load for it.

Codex may use a shell command to read the file. If you only want a test plan,
“don't run the tests” or “kör inga tester” still allows that read. A blanket
ban on commands can prevent the skill from loading.

Edit the source in `.agents/skills/`. Claude Code reads the same files through
relative directory symlinks in `.claude/skills/`. If Git checks out a link as
a small text file, use a checkout with symlink support. On Windows, enable
symlink creation first and clone with `git clone -c core.symlinks=true`.

When adding a shared skill, link it from [the project index](../AGENTS.md#project-skills),
allow its Claude link by name in `.gitignore` and stage both skill paths.
Run `python3 -m unittest scripts.tests.test_agent_skills` from
the repository root to check the links and local exclusions.

### Code Quality Requirements

**Python (Backend):**
- **Style**: PEP 8 compliance with Black formatting
- **Type Safety**: Full type hints for all functions
- **Documentation**: Docstrings for public APIs
- **Testing**: Unit tests with pytest

**TypeScript (Frontend):**
- **Style**: ESLint configuration with strict rules
- **Type Safety**: Strict TypeScript configuration
- **Components**: React with Astryx, following the web-next component rules
- **Testing**: Vitest for unit tests, Playwright for E2E

### Domain-Driven Design Patterns

When adding new features, follow the established DDD patterns:

<details>
<summary>🏛️ Click to view DDD implementation example</summary>

**1. Create Domain Entity:**
```python
# assistants/assistant.py
@dataclass
class Assistant:
    id: UUID
    space_id: UUID
    name: str
    description: str
    system_prompt: str
    completion_model_id: UUID
    
    def update_system_prompt(self, prompt: str) -> None:
        """Update assistant's system prompt with validation."""
        if not prompt.strip():
            raise ValueError("System prompt cannot be empty")
        self.system_prompt = prompt.strip()
```

**2. Define Repository Interface:**
```python
# assistants/assistant_repo.py
class AssistantRepository(Protocol):
    async def find_by_id(self, id: UUID) -> Optional[Assistant]:
        """Find assistant by ID."""
        ...
    
    async def save(self, assistant: Assistant) -> None:
        """Save assistant to storage."""
        ...
```

**3. Implement Service Layer:**
```python
# assistants/assistant_service.py
class AssistantService:
    def __init__(self, repo: AssistantRepository):
        self._repo = repo
    
    async def create_assistant(self, request: CreateAssistantRequest) -> Assistant:
        """Create new assistant with validation."""
        assistant = Assistant(
            id=uuid4(),
            space_id=request.space_id,
            name=request.name,
            description=request.description,
            system_prompt=request.system_prompt,
            completion_model_id=request.completion_model_id
        )
        await self._repo.save(assistant)
        return assistant
```

**4. Create API Layer:**
```python
# assistants/api/assistant_router.py
@router.post("/assistants", response_model=AssistantResponse)
async def create_assistant(
    request: CreateAssistantRequest,
    service: AssistantService = Depends()
) -> AssistantResponse:
    """Create a new AI assistant."""
    assistant = await service.create_assistant(request)
    return AssistantResponse.from_domain(assistant)
```

</details>

---

## 🧪 Testing Guidelines

### Backend Testing

**Test Structure:**
```
tests/
├── unittests/           # Domain-organized unit tests
│   ├── assistants/
│   │   ├── test_assistant.py
│   │   ├── test_assistant_service.py
│   │   └── test_assistant_factory.py
│   └── conftest.py      # Shared test fixtures
└── fixtures.py          # Test data factories
```

**Testing Patterns:**
```python
# Test domain entity
def test_assistant_update_system_prompt():
    assistant = AssistantFactory.create()
    new_prompt = "You are a helpful assistant."
    
    assistant.update_system_prompt(new_prompt)
    
    assert assistant.system_prompt == new_prompt

# Test service layer
async def test_create_assistant():
    repo = MockAssistantRepository()
    service = AssistantService(repo)
    request = CreateAssistantRequest(
        space_id=uuid4(),
        name="Test Assistant",
        description="Test description",
        system_prompt="Test prompt",
        completion_model_id=uuid4()
    )
    
    assistant = await service.create_assistant(request)
    
    assert assistant.name == "Test Assistant"
    assert repo.saved_assistant == assistant
```

**Run Tests:**
```bash
cd backend

# Run all tests
uv run pytest

# Run specific domain tests
uv run pytest tests/unittests/assistants/

# Run specific test
uv run pytest tests/unittests/assistants/test_assistant.py::test_assistant_update_system_prompt
```

### Frontend Testing

Follow [the frontend testing guide](../frontend/TESTING.md). Use Vitest for
logic and component tests and Playwright for browser flows.

```bash
cd frontend
bun run test:web-next   # React unit and component tests
bun run test:watch      # React watch mode
bun run test            # Both apps and the development lifecycle
bun run check
bun run lint
```

---

## 🔄 Development Workflow

### Branch Strategy

```mermaid
---
config:
  gitGraph:
    mainBranchName: develop
---
gitGraph
    commit id: "develop"
    branch feature/new-assistant-type
    checkout feature/new-assistant-type
    commit id: "feat: add domain entity"
    commit id: "feat: add service layer"
    commit id: "feat: add API endpoints"
    commit id: "test: add comprehensive tests"
    checkout develop
    commit id: "feat(assistants): add new assistant type (#123)"
```

> Pull requests are squash-merged, so each one lands on `develop` as a single commit. Features always flow back to `develop`. Version tags live on `release/vX.Y` branches (for example `release/v2.0` and `release/v2.1`), not on `develop`. See [DEPLOYMENT_WORKFLOW.md](./DEPLOYMENT_WORKFLOW.md) for the full release flow.

**Branch Naming:**
- `feature/description` - New features
- `fix/description` - Bug fixes
- `docs/description` - Documentation updates
- `refactor/description` - Code refactoring
- `test/description` - Test improvements

CI also accepts `feat/`, `hotfix/`, `security/`, `chore/`, `deps/`, `ci/`, `perf/` and `remove/`, and fails a pull request whose branch has none of the allowed prefixes.

### Commit Message Format

Follow [Conventional Commits](https://www.conventionalcommits.org/):

```
type(scope): description

[optional body]

[optional footer]
```

**Examples:**
```bash
feat(assistants): add system prompt validation
fix(spaces): resolve permission check bug
docs(api): update assistant endpoint documentation
test(users): add integration tests for user creation
```

### Pull Request Process

The step-by-step flow is in [Quick Start for Contributors](#-quick-start-for-contributors). These rules apply to every pull request:

1. **Create Focused PRs**: One issue, one pull request. Split unrelated changes.
2. **Use a Conventional Commit Title**: For a pull request with several commits, the title becomes the squash commit title on `develop`; a single-commit pull request uses its commit message.
3. **Link the Issue**: Write `Fixes #123` under **Planning** in the template.
4. **Write Clear Descriptions**: Explain what changes and why.
5. **Include Tests**: All new functionality requires tests.
6. **Update Documentation**: Keep docs synchronized with code changes.
7. **Describe the User-facing Change**: Fill in the `## User-facing` section of the PR template (one or two sentences from the user's point of view, or `No`) and give anything worth pointing at a `data-tour="…"` anchor. Release notes are drafted from these sections — see [`frontend/packages/whats-new/PLAYBOOK.md`](../frontend/packages/whats-new/PLAYBOOK.md).
8. **Labels**: Every PR needs one change type and at least one area, as described in the [required-label policy](../.github/PROJECT_WORKFLOW.md#required-labels). If you cannot add labels, a maintainer adds them.
9. **Review**: A Core Maintainer reviews the pull request. A maintainer can add an advisory AI code and security review from the [Review Agent](https://github.com/CCimen/review-agent) by commenting `/review`; fix or answer each finding, and comment `/review` again after new commits. A Core Maintainer approves contributions from outside the team, and only people with write access can add a pull request to the merge queue; the Core Maintainers do the ordinary merges. See [Governance and Roles](https://docs.eneo.ai/dev/contributing/governance).

**PR Template:** GitHub fills in the [pull request template](../.github/pull_request_template.md) when you open a PR. Its sections are **Changes**, **Why**, **Planning**, **User-facing**, **Testing**, **Accessibility** (for UI changes) and **Screenshots**.

---

## 🗄️ Database Changes

### Migration Guidelines

**Creating Migrations:**
```bash
cd backend

# Generate migration for model changes
uv run alembic revision --autogenerate -m "add assistant categories"

# Review generated migration file
# Edit if necessary for data migrations or complex changes

# Apply migration locally
uv run alembic upgrade head

# Test rollback
uv run alembic downgrade -1
uv run alembic upgrade head
```

**Migration Best Practices:**
- Always review auto-generated migrations
- Include data migrations when schema changes affect existing data
- Test both upgrade and downgrade paths
- Use descriptive migration messages
- Never edit applied migrations; create new ones

**Example Migration:**
```python
# alembic/versions/add_assistant_categories.py
def upgrade() -> None:
    # Add new column
    op.add_column('assistants', sa.Column('category', sa.String(50), nullable=True))
    
    # Populate existing records with default value
    op.execute("UPDATE assistants SET category = 'general' WHERE category IS NULL")
    
    # Make column non-nullable
    op.alter_column('assistants', 'category', nullable=False)

def downgrade() -> None:
    op.drop_column('assistants', 'category')
```

---

## 🌍 Internationalization

Eneo supports Swedish and English. When adding new features:

**Adding New Text:**
```typescript
// frontend/apps/web/src/lib/paraglide/messages.js

// Add new message keys
export const messages = {
    en: {
        assistants: {
            create_button: "Create Assistant",
            delete_confirm: "Are you sure you want to delete this assistant?"
        }
    },
    sv: {
        assistants: {
            create_button: "Skapa Assistent", 
            delete_confirm: "Är du säker på att du vill ta bort denna assistent?"
        }
    }
};

// Use in components
import * as m from '$lib/paraglide/messages.js';

<button>{m.assistants_create_button()}</button>
```

**Translation Guidelines:**
- All user-facing text must be translatable
- Use descriptive message keys
- Provide context for translators in comments
- Test both language versions
- Swedish should feel natural, not translated

---

## 🔐 Security Guidelines

### Security Requirements

**Data Protection:**
- Never log or expose sensitive data (API keys, passwords, PII)
- Validate all input at API boundaries
- Use parameterized queries to prevent SQL injection
- Implement proper access controls for all endpoints

**Authentication & Authorization:**

Every HTTP and WebSocket endpoint must declare who it accepts and who may call it with `@endpoint_access`, directly below the route decorator. The application refuses to start if a route is missing a declaration. Domain services still check space membership, tenant boundaries and ownership.

```python
@router.post(
    "/{provider_id}/test/",
    response_model=ProviderTestResult,
    description="Test connectivity using the provider's stored credentials.",
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Permission.ADMIN,
    reason="Uses organization-managed provider credentials.",
)
async def test_provider(provider_id: UUID, user: CurrentUser):
    ...
```

See *Declare access on every endpoint* in [Security for Contributors](https://docs.eneo.ai/dev/contributing/security) for the rules and the tests to add.

### Vulnerability Reporting

**Security Issues:**
- Report security vulnerabilities privately, preferably on GitHub through [**Security → Report a vulnerability**](https://github.com/eneo-ai/eneo/security/advisories/new), or by email to security@sundsvall.se. Never use a public issue, pull request or discussion.
- Include detailed reproduction steps
- Allow reasonable time for fix before public disclosure
- Security fixes receive priority handling

See [SECURITY.md](SECURITY.md) for what to include and the response targets.

---

## 📦 Dependencies

### Adding Dependencies

**Backend Dependencies:**
```bash
cd backend

# Add runtime dependency
uv add package-name

# Add development dependency  
uv add --group dev package-name

# Update pyproject.toml with specific version constraints
# Commit both pyproject.toml and uv.lock
```

**Frontend Dependencies:**
```bash
cd frontend

# Add dependency to specific package
bun add package-name --filter web

# Add shared dependency to workspace root
bun add package-name -w

# Add development dependency
bun add -d package-name
```

**Dependency Guidelines:**
- Justify new dependencies in PR description
- Prefer well-maintained packages with active communities
- Consider bundle size impact for frontend dependencies
- Pin major versions to avoid breaking changes
- Regularly audit and update dependencies

---

## 📚 Documentation Standards

For product documentation and release notes, start with the
[documentation authoring guide](../frontend/apps/docs-site/AUTHORING.md).
It owns branch selection, page placement and the distinction between detailed
guides and user-facing release announcements.

### Code Documentation

**Python Docstrings:**
```python
async def create_assistant(
    self, 
    request: CreateAssistantRequest,
    user: User
) -> Assistant:
    """Create a new AI assistant.
    
    Args:
        request: Assistant creation parameters including name, description,
                and configuration settings.
        user: The user creating the assistant, used for authorization.
    
    Returns:
        The created assistant instance with generated ID.
    
    Raises:
        ValidationError: If request parameters are invalid.
        AuthorizationError: If user lacks permission to create assistants.
        
    Example:
        >>> request = CreateAssistantRequest(name="Helper", ...)
        >>> assistant = await service.create_assistant(request, user)
        >>> assert assistant.name == "Helper"
    """
```

**TypeScript Documentation:**
```typescript
/**
 * Creates a new assistant with the provided configuration.
 * 
 * @param data - Assistant creation parameters
 * @returns Promise resolving to the created assistant
 * @throws {ValidationError} When data is invalid
 * @throws {AuthorizationError} When user lacks permissions
 * 
 * @example
 * ```typescript
 * const assistant = await createAssistant({
 *   name: "Helper",
 *   description: "A helpful assistant"
 * });
 * ```
 */
async function createAssistant(data: CreateAssistantData): Promise<Assistant> {
    // Implementation...
}
```

### API Documentation

All API endpoints automatically generate OpenAPI documentation. Ensure:
- Clear endpoint descriptions
- Comprehensive request/response models
- Example requests and responses
- Error status codes and descriptions

---

## 🎯 Contribution Areas

### High-Priority Areas

**1. AI Model Integration:**
- Add support for new AI providers
- Improve model switching and fallback logic
- Optimize token usage and cost management

**2. User Experience:**
- Enhance accessibility features
- Improve mobile responsiveness  
- Streamline onboarding workflows

**3. Performance:**
- Optimize database queries
- Improve vector search performance
- Enhance caching strategies

**4. Security & Compliance:**
- Strengthen authentication mechanisms
- Improve audit logging
- Enhance GDPR compliance features
- Multi-tenant security enhancements

**5. Multi-Tenancy & Enterprise Features:**
- Per-tenant resource quotas and limits
- Federation provider integrations (new IdPs)
- Credential management improvements
- Observability and debugging tools

**6. Knowledge Management:**
- Website crawler enhancements (pagination, JavaScript rendering)
- HTTP authentication for protected resources
- Document processing improvements
- Semantic search optimization

### Good First Issues

New contributors should look for issues labeled [`good first issue`](https://github.com/eneo-ai/eneo/labels/good%20first%20issue) or [`help wanted`](https://github.com/eneo-ai/eneo/labels/help%20wanted):
- Documentation improvements
- UI component enhancements
- Test coverage improvements
- Bug fixes with clear reproduction steps

---

## 🏢 Community Guidelines

### Code of Conduct

Eneo follows the [Contributor Covenant Code of Conduct](https://www.contributor-covenant.org/). All contributors are expected to:

- Use welcoming and inclusive language
- Respect differing viewpoints and experiences
- Accept constructive criticism gracefully
- Focus on what is best for the community
- Show empathy towards other community members

### Communication Channels

**Development Discussion:**
- GitHub Issues for bugs and feature requests
- GitHub Discussions for general questions
- Pull Request comments for code review

**Community Support:**
- GitHub Discussions for community questions, open to everyone
- [Forum](https://forum.eneo.ai) and [chat](https://chat.eneo.ai) for public-sector employees (both require a public-sector email address)
- Email: digitalisering@sundsvall.se for organizations that want to join the collaboration; see [Samarbetsforum](https://eneo.ai/samarbetsforum.html) for how Eneo is governed

### Recognition

Contributors are recognized through:
- Contribution credits in release notes
- GitHub contributor statistics
- Special recognition for significant contributions
- Invitation to contributor meetings (for active contributors)

---

## 🚢 Release Process

### Version Numbering

Eneo follows [Semantic Versioning](https://semver.org/):
- **MAJOR**: Breaking changes
- **MINOR**: New features, backward compatible
- **PATCH**: Bug fixes, backward compatible

### Contributing to Releases

- A release is stabilised on its `release/vX.Y` branch through RC tags, while `develop` continues
- Fixes reach the release branch through pull requests approved by someone with write access other than the author
- Core Maintainers decide what enters the merge queue, cut release branches and publish releases
- User-facing notes go in `frontend/packages/whats-new/releases.json`; operator notes go in the GitHub release

---

## 🤝 Getting Help

### For New Contributors

**Getting Started:**
1. Join the [GitHub Discussions](https://github.com/eneo-ai/eneo/discussions)
2. Look for `good first issue` and `help wanted` labels
3. Read through existing code to understand patterns
4. Ask questions in discussions or issue comments

**Mentorship:**
- Experienced contributors provide guidance on complex features
- Code review feedback helps learn best practices
- Pair programming sessions available for significant contributions

### For Experienced Contributors

**Advanced Topics:**
- Architecture decision discussions
- Performance optimization strategies
- Security review processes
- Integration with public sector requirements

---

## 📈 Success Metrics

### Contribution Quality

**Code Quality Metrics:**
- No critical security vulnerabilities
- Performance regression prevention
- Documentation completeness

**Community Health:**
- Responsive code review (within 48 hours)
- Constructive feedback culture
- Knowledge sharing through documentation
- Inclusive contribution environment

---

Thank you for contributing to Eneo! Your work helps make AI technology democratic and accessible to public sector organizations worldwide. Together, we're building a platform that truly serves the public interest.

**Questions?** Join our [GitHub Discussions](https://github.com/eneo-ai/eneo/discussions) or reach out to digitalisering@sundsvall.se
