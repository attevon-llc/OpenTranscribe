# Contributing to OpenTranscribe

Thank you for your interest in contributing to OpenTranscribe! This document provides guidelines and information for contributors.

> **Outside code contributions are not accepted for now.** Issues and pull requests are still
> welcome as bug reports and suggestions, and we read all of them, but the maintainer implements
> accepted changes personally. We plan to open contributions later, with a contributor agreement;
> this page will be updated when that happens. Thank you for your interest and your understanding.

## 🌟 Ways to Contribute

### 🐛 Bug Reports
- Report bugs using GitHub Issues
- Include detailed reproduction steps
- Provide environment information
- Attach relevant logs and screenshots

### 💡 Feature Requests
- Suggest new features via GitHub Issues
- Provide clear use cases and benefits
- Consider implementation complexity
- Discuss with maintainers before starting work

### 🔧 Code Contributions (not accepted for now)
Pull requests are read as suggestions; the maintainer will implement accepted changes. The list below describes the areas where ideas are most useful.
- Fix bugs and implement features
- Improve documentation
- Add tests and improve coverage
- Optimize performance

### 📚 Documentation
- Improve existing documentation
- Add examples and tutorials
- Fix typos and clarify instructions
- Translate documentation

## 🚀 Getting Started

### Development Environment Setup

1. **Prerequisites**
   ```bash
   # Required software: see the Host prerequisites table below
   - Git

   # Recommended
   - NVIDIA GPU with CUDA support (for AI processing)
   - 16GB+ RAM (for large models)
   - Visual Studio Code with recommended extensions

   # GPU-free development
   # ./opentr.sh start dev --lite   uses cloud ASR providers instead of a local GPU.
   # This is the fastest way to run a working dev environment without GPU hardware.
   ```

   **Host prerequisites**

   | Tool | Needed for | Version comes from |
   |---|---|---|
   | Docker with Compose 2.24.0 or newer | every stack | `OT_COMPOSE_MIN_VERSION` in `opentranscribe.sh` |
   | NVIDIA Container Toolkit | GPU work | the toolkit's own install guide |
   | Python 3.13 or 3.12 | `backend/venv` (hooks, mypy, pytest outside Docker) | `backend/requirements-dev.txt` |
   | Node | frontend and docs site | `frontend/.nvmrc` |
   | Rust (rustup installs it) | `engine/` | `engine/rust-toolchain.toml` |
   | `cargo-nextest` | engine tests | the header of `scripts/engine/engine-cargo-hook.sh` |
   | pre-commit | every commit | `backend/venv/bin/pre-commit install --install-hooks`, once per checkout |
   | k3d | the chart install tests | its release page |
   | shellcheck, helm, kubeconform | shell and chart hooks | pinned hook environments or images, nothing to install |

2. **Fork and Clone**
   ```bash
   # Fork the repository on GitHub
   # Clone your fork
   git clone https://github.com/yourusername/OpenTranscribe.git
   cd OpenTranscribe

   # Add upstream remote
   git remote add upstream https://github.com/attevon-llc/OpenTranscribe.git
   ```

3. **Environment Setup**
   ```bash
   # Make utility script executable
   chmod +x opentr.sh

   # Copy environment template
   cp .env.example .env
   # Edit .env with your settings if needed

   # Start development environment
   ./opentr.sh start dev
   ```

4. **Verify Setup**
   ```bash
   # Check all services are running
   ./opentr.sh status

   # Access the application
   # Frontend: http://localhost:5173
   # API: http://localhost:5174/api/docs
   # Flower: http://localhost:5175/flower
   ```

## 🏗️ Development Workflow

### Branch Strategy
```bash
# Create feature branch from master (this repo's default branch is master, not main)
git checkout master
git pull upstream master
git checkout -b feature/your-feature-name

# For bug fixes
git checkout -b fix/issue-description

# For documentation
git checkout -b docs/improvement-description
```

### Making Changes

#### Backend Development
```bash
# Navigate to backend
cd backend/

# Install dependencies (if developing outside Docker). Python 3.12+; the nodeps step is
# mandatory (it installs whisperx/faster-whisper/gliner), and requirements-dev.txt carries
# the mypy/types pins the pre-commit hook mirrors.
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
pip install --no-deps -r requirements-nodeps.txt
pip install -r requirements-dev.txt

# Run tests
./opentr.sh shell backend
pytest tests/

# Code style (ruff replaces black, isort, flake8)
ruff check --fix app/
ruff format app/
```

#### Frontend Development
```bash
# Navigate to frontend
cd frontend/

# Install dependencies
npm install

# Run tests
npm run test

# Code style
npm run lint
npm run lint:fix

# Type checking
npm run check
```

### Testing Requirements

Testing is **local-first**: the GitHub Actions `backend-tests` and
`frontend-tests` jobs are a safety net (unit/API tests against a fresh
Postgres, vitest), but the complete suite needs the live dev stack
(`./opentr.sh start dev`) and runs locally:

```bash
# THE pre-merge gate — runs everything (ungated + security-gated suites in
# both FIPS modes + integration tests) against the live stack
./scripts/test/run-integration-tests.sh        # flags: --coverage --e2e-smoke --cleanup
```

#### Backend Tests
- **Unit Tests**: Test individual functions and classes
- **Integration Tests**: Test API endpoints and database operations
- **Service Tests**: Test business logic and external integrations

Object-store (Silo) and OpenSearch backed tests auto-enable when the dev stack is
reachable (see `backend/tests/conftest.py` service detection) and skip
otherwise. Security suites are opt-in via `RUN_*` env vars (the gate
script sets them all).

```bash
source backend/venv/bin/activate && cd backend/

# Run all tests (parallel by default, integration-marked tests excluded)
pytest tests/

# Run specific test file
pytest tests/api/endpoints/test_files.py

# Run with coverage (ENFORCED: backend/pyproject.toml's `fail_under = 86` is a hard
# pytest-cov gate — a run below the floor exits non-zero. It is a ratchet floor set
# just below the measured value, so it fails on a regression, not on failing to improve.)
pytest --cov=app tests/

# Run the integration-marked tests (live stack required)
pytest -m integration tests/
```

#### Frontend Tests
- **Component Tests**: Test individual Svelte components (vitest + Testing Library)
- **Store/Util Tests**: Test state management and pure helpers

```bash
cd frontend/
npm run test              # vitest, single pass
npm run test:watch        # watch mode
npm run test:coverage     # with coverage (genuinely report-only — CI never runs this)
```

#### Browser E2E Tests (Playwright, against the live stack)
```bash
./scripts/test/e2e/run-e2e.sh                # full suite, headless
./scripts/test/e2e/run-e2e-smoke.sh          # quick read-mostly subset
./scripts/test/e2e/run-e2e.sh -m upload      # by marker: upload, search, settings,
                                        # transcription, gallery, auth, visual
```

### Code Quality Standards

#### Python (Backend)
```python
# Type hints required
def process_file(file_id: int, user: User) -> ProcessResult:
    """Process a file with proper type hints."""
    pass

# Google-style docstrings
def transcribe_audio(audio_path: str) -> Dict[str, Any]:
    """
    Transcribe audio file using WhisperX.

    Args:
        audio_path: Path to the audio file

    Returns:
        Dictionary containing transcription results

    Raises:
        TranscriptionError: If transcription fails
    """
    pass

# Error handling
try:
    result = risky_operation()
except SpecificError as e:
    logger.error(f"Operation failed: {e}")
    raise ErrorHandler.file_processing_error("operation", e)
```

#### TypeScript (Frontend)
```typescript
// Interfaces for all data structures
interface User {
  id: number;
  email: string;
  is_superuser: boolean;
}

// Proper component props
interface FileUploaderProps {
  onUpload: (file: File) => void;
  acceptedTypes: string[];
  maxSize: number;
}

// Error handling
try {
  const response = await api.uploadFile(file);
  addNotification({ type: 'success', message: 'File uploaded' });
} catch (error) {
  addNotification({ type: 'error', message: error.message });
}
```

#### CSS (Frontend)
```css
/* Use CSS variables for theming */
.component {
  background-color: var(--background-color);
  color: var(--text-color);
  border: 1px solid var(--border-color);
}

/* Mobile-first responsive design */
.container {
  width: 100%;
  padding: 1rem;
}

@media (min-width: 768px) {
  .container {
    padding: 2rem;
  }
}

/* Semantic class names */
.file-upload-zone {
  /* Not .blue-box */
}
```

### Commits and pre-commit

- **Conventional commits**: `<type>(<scope>): <summary>` in the imperative mood. Types: feat, fix,
  docs, style, refactor, test, build, chore, security, perf. A `commit-msg` hook enforces it.
- **Every commit must pass pre-commit; never use `--no-verify`.** Run both tiers through the
  concurrency-guarded wrapper before pushing (CI runs both):
  ```bash
  backend/venv/bin/pre-commit install --install-hooks   # once per checkout
  scripts/dev/safe-precommit.sh run --all-files                       # commit-stage tier
  scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push # push-stage tier
  ```
  See the [Developer Guide](https://docs.opentranscribe.app/docs/developer-guide/contributing) for the
  hook inventory.
- Fix what a hook reports rather than suppressing it (`noqa`, `type: ignore`, allowlist entries).

## 📋 Pull Request Process

### Before Submitting
1. **Update Documentation**
   - Update relevant README files
   - Add docstrings and comments
   - Update API documentation if needed

2. **Test Your Changes**
   - Run full test suite
   - Test manually in browser
   - Verify no regressions

3. **Code Quality**
   - Follow coding standards
   - Run linting and formatting
   - Fix any warnings or errors

### Pull Request Template
Opening a PR pre-fills `.github/PULL_REQUEST_TEMPLATE.md`: description, type of change, changes
made, testing, frontend/backend checklists (light and dark mode, migrations, error handling),
documentation and screenshots. Fill every section that applies.

### Review Process
1. **Automated Checks**
   - CI/CD pipeline runs tests
   - Code quality checks pass
   - Security scans complete

2. **Human Review**
   - At least one maintainer review required
   - Address feedback and suggestions
   - Update code based on review

3. **Approval and Merge**
   - All checks pass
   - Approved by maintainer
   - Merge to `master` with a **merge commit** (`--no-ff`) — this repo never squash-merges;
     each commit is a documentation artifact

## 🐛 Issue Guidelines

### Bug Reports
Include the following information:

````markdown
## Bug Description
Clear description of what the bug is

## To Reproduce
Steps to reproduce the behavior:
1. Go to '...'
2. Click on '....'
3. Scroll down to '....'
4. See error

## Expected Behavior
What you expected to happen

## Screenshots
If applicable, add screenshots

## Environment
- OS: [e.g. Ubuntu 20.04]
- Browser: [e.g. Chrome 91]
- Docker version: [e.g. 20.10.8]
- GPU: [e.g. NVIDIA RTX 3080]

## Additional Context
Any other context about the problem

## Logs
Relevant log outputs:
```bash
./opentr.sh logs backend
```
````

### Feature Requests
```markdown
## Feature Description
Clear description of the feature you'd like

## Problem Statement
What problem does this solve?

## Proposed Solution
How should this work?

## Alternatives Considered
Other solutions you've considered

## Additional Context
Any other context, mockups, or examples
```

## 🔒 Security

### Reporting Security Issues
- **DO NOT** create public issues for security vulnerabilities
- Use GitHub's **private vulnerability reporting**:
  [Report a vulnerability](https://github.com/attevon-llc/OpenTranscribe/security/advisories/new)
- Include a detailed description and reproduction steps
- Allow time for a fix before public disclosure

`SECURITY.md` at the repository root is the authoritative policy, including the
acknowledgement and disclosure timelines. **Do not add an email address here** — this section
previously advertised `security@opentranscribe.com`, which nobody reads, so a real report would
have gone nowhere.

### Security Guidelines
- Never commit secrets or API keys
- Use environment variables for sensitive data
- Follow OWASP security practices
- Validate all user inputs
- Use parameterized database queries

## 📖 Documentation Guidelines

### Writing Style
- **Clear and Concise**: Use simple, direct language
- **Examples**: Include code examples and screenshots
- **Structure**: Use headings, lists, and formatting consistently
- **Audience**: Write for developers with varying experience levels

### Documentation Types
1. **README Files**: Quick start and overview
2. **API Documentation**: Endpoint descriptions and examples
3. **Tutorials**: Step-by-step guides
4. **Reference**: Comprehensive technical details

### Documentation Standards
````markdown
# Use proper heading hierarchy

## Level 2 headings for main sections

### Level 3 for subsections

- Use bullet points for lists
- `Use backticks for code`
- **Bold for emphasis**
- *Italic for terms*

```bash
# Code blocks with language specification
./opentr.sh start dev
```
````

## 🎯 Best Practices

### Performance
- **Frontend**: Lazy load components, optimize images, minimize bundle size
- **Backend**: Use async/await, implement caching, optimize database queries
- **AI Processing**: Batch operations, use GPU when available, monitor memory usage

### Accessibility
- Use semantic HTML elements
- Provide alt text for images
- Ensure keyboard navigation works
- Test with screen readers
- Maintain good color contrast

### Internationalization
- Use translation keys instead of hardcoded strings
- The UI supports 12 languages: English, Spanish, French, German, Italian, Portuguese, Dutch, Chinese, Japanese, Korean, Russian, Arabic
- Translation JSON files live in `frontend/src/lib/i18n/locales/`
- Support RTL languages
- Consider cultural differences in UX
- Test with different locales

### Blackwell GPU Development
- NVIDIA Blackwell GPUs (RTX 50-series, GB10x/GB20x, DGX Spark) run the same engine image as every other card: the engine ships an `sm120` kernel tier (`engine/crates/ot-ptx-sm120`), selected per GPU by its profile under `engine/config/profiles/`. There is no separate Blackwell Dockerfile, compose overlay or build target.
- Kernel tiers (sm75, sm80, sm86, sm89, sm120) and per-card budgets live in `engine/config/`

## 🏆 Recognition

### Contributors
- Contributors are credited through the GitHub contributors graph and the commit history
- Significant contributions are highlighted in release notes
- Regular contributors may be invited as maintainers

## 📞 Getting Help

### Community Support
- **GitHub Issues**: bug reports and feature requests — see the guidelines above
- **GitHub Discussions**: general questions, if enabled on the repository

### Direct Contact
- Open an issue, or comment on the one you are interested in. There is no separate mailing
  list, chat server, or office-hours schedule — earlier versions of this page advertised a
  Discord, a Stack Overflow tag, an email alias and a weekly office hour, none of which
  exist.

### Resources
- [Development Environment Setup Guide](../backend/README.md)
- [Frontend Development Guide](../frontend/README.md)
- [API Documentation](http://localhost:5174/api/docs)
- [Architecture Overview](../backend/app/README.md)

---

Thank you for contributing to OpenTranscribe! Your efforts help make AI-powered transcription accessible to everyone. 🎉
