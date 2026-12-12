# AI Software Development Team

A Python-based multi-agent system that turns natural language requirements into small Python projects. Four specialized AI agents collaborate to plan, generate, review, and test source code using LangChain and LangGraph.

## Features

- Generate projects containing 1–5 Python source files using the standard library.
- Plan module responsibilities, public interfaces, and dependencies.
- Validate generated code and perform AI-assisted code reviews.
- Generate pytest suites and execute them inside restricted Docker containers.
- Automatically retry eligible validation, review, and test failures within a configurable attempt limit.
- Preserve generated test suites across repair attempts.
- Support OpenRouter and Anthropic as LLM providers.

## Architecture

```mermaid
flowchart LR
    A[Planner] --> B[Developer]
    B --> C[Reviewer]
    C --> D[Tester]
    D --> E[Docker / pytest]
    E -->|Passed| F[Completed]
    B -->|Validation feedback| B
    C -->|Review feedback| B
    E -->|Test feedback| B
```

The Planner defines the project structure, the Developer implements modules in dependency order, the Reviewer evaluates the implementation, and the Tester generates tests. LangGraph coordinates the workflow and repair loops. Retries are bounded, and unrecoverable errors stop execution.

## Technology Stack

Python 3.12 · LangChain · LangGraph · Pydantic · OpenRouter · Anthropic · Docker · pytest

## Project Structure

```text
ai-software-development-team/
├── agents/       # Planner, Developer, Reviewer, and Tester
├── prompts/      # Agent instructions
├── core/         # LLM provider and error handling
├── schemas/      # Project and module validation
├── tools/        # Project file management
├── workflows/    # LangGraph orchestration and feedback loops
├── sandbox/      # Docker execution and environment checks
├── tests/        # Automated system tests
├── main.py      # CLI entry point
├── langgraph.json
├── requirements.txt
└── .env.example
```

## Getting Started

**Prerequisites:** Python 3.12, Docker running in Linux container mode, and an API key for OpenRouter or Anthropic.

From the project root, run the following commands in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
docker build -t ai-team-pytest:1 sandbox/image
python -m sandbox.environment_check
```

Edit `.env` and configure your preferred provider:

- **OpenRouter:** Set `LLM_PROVIDER=openrouter`, `OPENROUTER_API_KEY`, and `OPENROUTER_MODEL`.
- **Anthropic:** Set `LLM_PROVIDER=anthropic`, `ANTHROPIC_API_KEY`, and `ANTHROPIC_MODEL`.

Choose a model compatible with the structured tool-output workflow. Never commit your `.env` file.

## Usage

```powershell
python main.py --request "Build a single-file calculator with basic arithmetic operations."
```

You can also run `python main.py` to enter a request interactively. Use `--max-attempts` to configure the development attempt limit (1–4, default: 3).

Generated projects are saved in separate workspaces under `generated_projects/`.

## Testing and Isolation

```powershell
python -m pytest -q tests/
```

Latest system test results: **192 passed, 3 skipped**.

Generated code is tested inside Docker with network access disabled, a read-only project mount, a non-root user, resource limits, and a 45-second execution timeout. Keep generated-code execution inside the sandbox.

This is an educational project. Generation and repair outcomes depend on the model and the complexity of the request. Passing generated tests does not guarantee complete correctness, and container isolation does not guarantee absolute security.
