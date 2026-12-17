<p align="center">
<picture>
  <img src="https://taiga.io/media/images/favicon.width-44.png">
</picture>
</p>

# Taiga MCP Bridge


[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![GHCR](https://img.shields.io/badge/ghcr.io-tetra--2023%2Fpytaiga--mcp-blue?logo=docker)](https://ghcr.io/tetra-2023/pytaiga-mcp)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

> **Community fork** of [talhaorak/pytaiga-mcp](https://github.com/talhaorak/pytaiga-mcp) with additional features, CI/CD, and ongoing maintenance.

## Overview

The Taiga MCP Bridge is a powerful integration layer that connects [Taiga](https://taiga.io/) project management platform with the Model Context Protocol (MCP), enabling AI tools and workflows to interact seamlessly with Taiga's resources.

This bridge provides a comprehensive set of tools and resources for AI agents to:
- Create and manage projects, epics, user stories, tasks, and issues in Taiga
- Track sprints and milestones
- Assign and update work items
- Query detailed information about project artifacts
- Manage project members and permissions

By using the MCP standard, this bridge allows AI systems to maintain contextual awareness about project state and perform complex project management tasks programmatically.

## Features

### Comprehensive Resource Support

The bridge supports the following Taiga resources with complete CRUD operations:

- **Projects**: Create, update, and manage project settings and metadata
- **Epics**: Manage large features that span multiple sprints
- **User Stories**: Handle detailed requirements and acceptance criteria
- **Tasks**: Track smaller units of work within user stories
- **Issues**: Manage bugs, questions, and enhancement requests
- **Sprints (Milestones)**: Plan and track work in time-boxed intervals

### Security & Configuration

- **Secure Credentials**: Environment variable authentication with credential protection - passwords and tokens never appear in logs or error messages
- **Auto-Authentication**: Configure `TAIGA_USERNAME` and `TAIGA_PASSWORD` environment variables for seamless startup without manual login
- **Token Authentication**: Use a pre-issued Taiga access token (`TAIGA_AUTH_TYPE=token`), for example after a GitLab/OIDC SSO login, with optional automatic renewal via a refresh token
- **Token Persistence**: Refreshed tokens can be stored in a versioned JSON file with `0600` permissions and atomic writes, so a restart does not require a new SSO login
- **Input Validation**: Allowlist-based parameter validation prevents unexpected data from reaching the Taiga API

### Response Filtering

All tools support a `verbosity` parameter to control response size, reducing AI context usage:

| Level | Description | Use Case |
|-------|-------------|----------|
| `minimal` | Core fields only (id, ref, subject, status, project) | Listing many items |
| `standard` | Common fields including version for updates (default) | Normal operations |
| `full` | Complete API response | Debugging, full details |

Example:
```python
# Get minimal response for efficient context usage
stories = client.call_tool("list_user_stories", {
    "project_id": 123,
    "verbosity": "minimal"
})
# Returns: [{"id": 1, "ref": 42, "subject": "...", "status": 1, "project": 123}, ...]
```

## Installation

This project uses [uv](https://github.com/astral-sh/uv) for fast, reliable Python package management.

### Prerequisites

- Python 3.12 or higher
- uv package manager

### Basic Installation

```bash
# Clone the repository
git clone https://github.com/TETRA-2023/pytaiga-mcp.git
cd pytaiga-mcp

# Install dependencies
./install.sh
```

### Development Installation

For development (includes testing and code quality tools):

```bash
./install.sh --dev
```

### Manual Installation

If you prefer to install manually:

```bash
# Production dependencies only
uv pip install -e .

# With development dependencies
uv pip install -e ".[dev]"
```

### Docker

Pull the pre-built image from GHCR:

```bash
docker pull ghcr.io/tetra-2023/pytaiga-mcp:latest
```

Or build locally:

```bash
docker build -t pytaiga-mcp .
```

Run with environment variables:

```bash
docker run -i --rm \
  -e TAIGA_API_URL=https://your-taiga-instance.com \
  -e TAIGA_USERNAME=your_username \
  -e TAIGA_PASSWORD=your_password \
  ghcr.io/tetra-2023/pytaiga-mcp:latest
```

Or with token authentication and persisted tokens:

```bash
docker run -i --rm \
  -e TAIGA_API_URL=https://your-taiga-instance.com \
  -e TAIGA_AUTH_TYPE=token \
  -e TAIGA_TOKEN=your_access_token \
  -e TAIGA_REFRESH_TOKEN=your_refresh_token \
  -e TAIGA_TOKEN_FILE=/data/taiga-tokens.json \
  -v taiga-tokens:/data \
  ghcr.io/tetra-2023/pytaiga-mcp:latest
```

The image runs as a non-root user and declares `/data` as the writable location for persisted tokens.

To use SSE transport instead of stdio, append `--sse`:

```bash
docker run --rm \
  -e TAIGA_API_URL=https://your-taiga-instance.com \
  -e TAIGA_USERNAME=your_username \
  -e TAIGA_PASSWORD=your_password \
  -p 8000:8000 \
  ghcr.io/tetra-2023/pytaiga-mcp:latest --sse
```

Example MCP client configuration (`.mcp.json`) for stdio transport:

```json
{
  "mcpServers": {
    "taigaApi": {
      "command": "docker",
      "args": [
        "run", "-i", "--rm",
        "-e", "TAIGA_API_URL",
        "-e", "TAIGA_USERNAME",
        "-e", "TAIGA_PASSWORD",
        "ghcr.io/tetra-2023/pytaiga-mcp:latest"
      ]
    }
  }
}
```

> **Note**: Use `-i` (interactive) without `-t` (pseudo-TTY) for stdio transport. The `-e VAR` form (without `=value`) forwards the variable from your host environment.

Example with token authentication (no username/password):

```json
{
  "mcpServers": {
    "taigaApi": {
      "command": "docker",
      "args": [
        "run", "-i", "--rm",
        "-e", "TAIGA_API_URL",
        "-e", "TAIGA_AUTH_TYPE",
        "-e", "TAIGA_TOKEN",
        "-e", "TAIGA_REFRESH_TOKEN",
        "-e", "TAIGA_TOKEN_FILE",
        "-v", "taiga-tokens:/data",
        "ghcr.io/tetra-2023/pytaiga-mcp:latest"
      ]
    }
  }
}
```

## Configuration

The bridge can be configured through environment variables or a `.env` file:

| Environment Variable | Description | Default |
| --- | --- | --- |
| `TAIGA_API_URL` | Base URL for the Taiga API (a trailing `/api/v1` is accepted) | http://localhost:9000 |
| `TAIGA_AUTH_TYPE` | Authentication type: `normal` (local accounts), `ldap`, or `token` | normal |
| `TAIGA_USERNAME` | Taiga username for auto-authentication | (none) |
| `TAIGA_PASSWORD` | Taiga password for auto-authentication | (none) |
| `TAIGA_TOKEN` | Taiga access token (token mode) | (none) |
| `TAIGA_REFRESH_TOKEN` | Taiga refresh token used to renew the access token | (none) |
| `TAIGA_AUTO_REFRESH` | Automatically renew the access token (`true`/`false`) | true |
| `TAIGA_TOKEN_REFRESH_MARGIN` | Seconds before expiration at which the token is renewed | 60 |
| `TAIGA_TOKEN_FILE` | JSON file used to persist tokens across restarts (empty = disabled) | (none) |
| `TAIGA_TRANSPORT` | Transport mode (stdio) | stdio |
| `LOG_LEVEL` | Logging level | INFO |

Create a `.env` file in the project root to set these values:

```
TAIGA_API_URL=https://api.taiga.io
TAIGA_USERNAME=your_username
TAIGA_PASSWORD=your_password
TAIGA_TRANSPORT=stdio
LOG_LEVEL=INFO
```

Or, for token authentication:

```
TAIGA_API_URL=https://taiga.example.com
TAIGA_AUTH_TYPE=token
TAIGA_TOKEN=your_access_token
TAIGA_REFRESH_TOKEN=your_refresh_token
TAIGA_TOKEN_FILE=/data/taiga-tokens.json
TAIGA_TRANSPORT=stdio
LOG_LEVEL=INFO
```

**Security Note**: Credentials and tokens are protected and will never appear in logs, error messages, or stack traces. When `TAIGA_USERNAME` and `TAIGA_PASSWORD` are configured, the server auto-authenticates on startup - no manual login required. The same applies to `TAIGA_AUTH_TYPE=token` with `TAIGA_TOKEN` (see [Token Authentication](#token-authentication-sso-gitlab-oidc)).

## Usage

### With stdio mode

Paste the following json in your Claude App's or Cursor's mcp settings section.

**Recommended**: Set credentials via environment variables in your shell profile rather than in config files to avoid exposing them in plaintext.

```json
{
    "mcpServers": {
        "taigaApi": {
            "command": "uv",
            "args": [
                "--directory",
                "<path to local pyTaigaMCP folder>",
                "run",
                "src/server.py"
            ],
            "env": {
                "TAIGA_TRANSPORT": "<stdio|sse>",                
                "TAIGA_API_URL": "<Taiga API Url (ex: http://localhost:9000)",
                "TAIGA_USERNAME": "<taiga username>",
                "TAIGA_PASSWORD": "<taiga password>"
            }
        }
}
```

### Running the Bridge

Start the MCP server with:

```bash
# Default stdio transport
./run.sh

# For SSE transport
./run.sh --sse
```

Or manually:

```bash
# For stdio transport (default)
uv run python src/server.py

# For SSE transport
uv run python src/server.py --sse
```

### Transport Modes

The server supports two transport modes:

1. **stdio (Standard Input/Output)** - Default mode for terminal-based clients
2. **SSE (Server-Sent Events)** - Web-based transport with server push capabilities

You can set the transport mode in several ways:
- Using the `--sse` flag with run.sh or server.py (default is stdio)
- Setting the `TAIGA_TRANSPORT` environment variable 
- Adding `TAIGA_TRANSPORT=sse` to your `.env` file

### Authentication Flow

#### Auto-Authentication (Recommended)

If `TAIGA_USERNAME` and `TAIGA_PASSWORD` environment variables are set, the server automatically authenticates on startup. You can omit `session_id` from tool calls to use the default session:

```python
# No login needed - uses auto-authenticated default session
projects = client.call_tool("list_projects", {})
stories = client.call_tool("list_user_stories", {"project_id": 123})
new_story = client.call_tool("create_user_story", {
    "project_id": 123,
    "subject": "New feature request"
})
```

#### Token Authentication (SSO, GitLab, OIDC)

Some self-hosted Taiga instances delegate authentication to an external identity provider (GitLab OAuth2, OIDC, SAML...). In that case there is no local Taiga password to give the bridge. Reuse instead the Taiga tokens issued after the web login:

1. Log in to the Taiga web UI through your SSO provider.
2. Open the browser developer tools → Application/Storage → Local Storage for the Taiga origin.
3. Copy the Taiga **access token** and **refresh token** values.
4. Verify the access token against the API:
   ```bash
   curl -H "Authorization: Bearer <ACCESS_TOKEN>" https://taiga.example.com/api/v1/users/me
   ```
5. Configure the bridge:
   ```
   TAIGA_API_URL=https://taiga.example.com
   TAIGA_AUTH_TYPE=token
   TAIGA_TOKEN=<ACCESS_TOKEN>
   TAIGA_REFRESH_TOKEN=<REFRESH_TOKEN>
   TAIGA_TOKEN_FILE=/data/taiga-tokens.json   # optional
   ```

No username/password is required in token mode.

**How renewal works**

- The bridge uses Taiga's official endpoint `POST /api/v1/auth/refresh` with `{"refresh": "<refresh token>"}`. Taiga answers `{"auth_token": "...", "refresh": "..."}`; the rotated refresh token is stored when present.
- When the access-token expiration is known (JWT `exp` claim, or `expires_at` from the token file), the token is renewed `TAIGA_TOKEN_REFRESH_MARGIN` seconds before it expires. Taiga access tokens are often opaque signed tokens rather than JWTs; in that case the bridge renews on the first HTTP 401 instead.
- A 401 response triggers at most one renewal and one replay of the request. This is safe even for writes: Taiga rejected the request before executing it. There is **no** replay after a timeout or a 5xx error, where the outcome is unknown.
- 403 responses are treated as authorization errors and never trigger a renewal.
- Renewals are serialized: concurrent MCP tool calls share a single refresh.
- If the refresh token is expired or revoked, Taiga answers 400/401/403. The bridge stops retrying and reports that an interactive re-authentication is required.

**Token persistence and precedence**

- A valid `TAIGA_TOKEN_FILE` takes precedence over the environment variables, because it contains the most recent (possibly rotated) tokens. Environment variables are the bootstrap values. Delete the file (or point `TAIGA_TOKEN_FILE` elsewhere) to start again from the environment.
- The file is versioned JSON:
  ```json
  {
    "version": 1,
    "access_token": "...",
    "refresh_token": "...",
    "expires_at": "2026-01-01T12:00:00+00:00",
    "api_url": "https://taiga.example.com"
  }
  ```
- It is written atomically (same-directory temporary file + `os.replace`) with mode `0600`. Group/other permissions trigger a warning.
- The file is bound to the configured `TAIGA_API_URL`: tokens stored for another instance are ignored, and persistence is disabled to avoid overwriting them.
- One process should own a given token file; do not share it between concurrently running servers.

**Limitations**

- The token file is a secret: it is protected by filesystem permissions, not encrypted by the bridge. Use a dedicated volume, Docker secrets, or full-disk encryption.
- A refresh token eventually expires or can be revoked: a new SSO login and new tokens are then required.
- There is no OAuth2/SSO flow in the bridge itself; it only consumes Taiga tokens.

#### Manual Session Management

For scenarios requiring multiple sessions or explicit control, use the session-based model:

1. **Login**: Authenticate using the `login` tool:
   ```python
   session = client.call_tool("login", {
       "username": "your_taiga_username",
       "password": "your_taiga_password",
       "host": "https://api.taiga.io" # Optional
   })
   # Save the session_id from the response
   session_id = session["session_id"]
   ```

2. **Using Tools and Resources**: Include the `session_id` in every API call:
   ```python
   # For resources, include session_id in the URI
   projects = client.get_resource(f"taiga://projects?session_id={session_id}")
   
   # For project-specific resources
   epics = client.get_resource(f"taiga://projects/123/epics?session_id={session_id}")
   
   # For tools, include session_id as a parameter
   new_project = client.call_tool("create_project", {
       "session_id": session_id,
       "name": "New Project",
       "description": "Description"
   })
   ```

3. **Check Session Status**: You can check if your session is still valid:
   ```python
   status = client.call_tool("session_status", {"session_id": session_id})
   # Returns information about session validity and remaining time
   ```

4. **Logout**: When finished, you can logout to terminate the session:
   ```python
   client.call_tool("logout", {"session_id": session_id})
   ```

### Example: Complete Project Creation Workflow

Here's a complete example of creating a project with epics and user stories:

```python
from mcp.client import Client

# Initialize MCP client
client = Client()

# Authenticate and get session ID
auth_result = client.call_tool("login", {
    "username": "admin",
    "password": "password123",
    "host": "https://taiga.mycompany.com"
})
session_id = auth_result["session_id"]

# Create a new project
project = client.call_tool("create_project", {
    "session_id": session_id,
    "name": "My New Project",
    "description": "A test project created via MCP"
})
project_id = project["id"]

# Create an epic
epic = client.call_tool("create_epic", {
    "session_id": session_id,
    "project_id": project_id,
    "subject": "User Authentication",
    "description": "Implement user authentication features"
})
epic_id = epic["id"]

# Create a user story in the epic
story = client.call_tool("create_user_story", {
    "session_id": session_id,
    "project_id": project_id,
    "subject": "User Login",
    "description": "As a user, I want to log in with my credentials",
    "epic_id": epic_id
})

# Logout when done
client.call_tool("logout", {"session_id": session_id})
```

## Development

### Project Structure

```
pytaiga-mcp/
├── src/
│   ├── server.py          # MCP server implementation with tools
│   ├── taiga_client.py    # Taiga API client wrapper
│   ├── token_manager.py   # Token authentication lifecycle (renewal, persistence)
│   └── config.py          # Configuration settings with Pydantic
├── tests/
│   ├── test_server.py     # Unit tests
│   ├── test_token_manager.py # Token lifecycle tests
│   ├── test_config.py     # Configuration tests
│   ├── test_token_auth_client.py # Token-aware client tests
│   ├── test_server_token_mode.py # Startup token-mode tests
│   ├── test_token_end_to_end.py # Fake Taiga server, full 401→refresh→replay
│   └── test_integration.py # Integration tests
├── .github/workflows/
│   └── ci.yml             # CI pipeline (test, lint, Docker, release)
├── .pre-commit-config.yaml # Pre-commit hooks (ruff, pytest)
├── Dockerfile             # Container image definition
├── docker-compose.example.yml # Example deployment with a token volume
├── pyproject.toml         # Project configuration and dependencies
├── install.sh             # Installation script
├── run.sh                 # Server execution script
└── README.md              # Project documentation
```

### Testing

Pre-commit hooks run automatically on each commit (ruff lint, ruff format, unit tests). To run manually:

```bash
# Run pre-commit hooks on all files
uv run pre-commit run --all-files

# Run tests directly
uv run pytest tests/ -m "not integration" -v --tb=short

# Run with coverage reporting
uv run pytest --cov=src
```

### Debugging and Inspection

Use the included inspector tool for debugging:

```bash
# Default stdio transport
./inspect.sh

# For SSE transport
./inspect.sh --sse

# For development mode
./inspect.sh --dev
```

## Error Handling

All API operations return standardized error responses in the following format:

```json
{
  "status": "error",
  "error_type": "ExceptionClassName",
  "message": "Detailed error message"
}
```

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `Token authentication requires at least one of TAIGA_TOKEN, ...` | Token mode is selected but nothing is configured. Set `TAIGA_TOKEN`, `TAIGA_REFRESH_TOKEN` or `TAIGA_TOKEN_FILE`. |
| `No Taiga token available` | The configured token file does not exist and no token environment variable is set. |
| `The Taiga refresh token is expired or revoked; a new interactive authentication is required.` | Log in again through the Taiga/SSO web UI, copy the new tokens and replace the environment values or delete the token file. |
| `Token file belongs to a different Taiga instance` | `TAIGA_API_URL` changed. Fix the URL or remove the stale token file. Persistence stays disabled to protect the other instance's tokens. |
| `Token file '...' has mode 644; it should be restricted to 0600.` | Run `chmod 600 <file>` (or fix the volume permissions). |
| `Could not persist refreshed Taiga tokens` | The token directory is not writable. In Docker, mount a volume owned by the non-root `appuser` at `/data`. |
| `Too many consecutive Taiga token refresh failures` | Taiga was unreachable several times. Fix connectivity and restart the server. |
| HTTP 401 even with a fresh token | Token from another instance, revoked session, or clock skew. Verify with `curl -H "Authorization: Bearer <token>" <TAIGA_API_URL>/api/v1/users/me`. |
| HTTP 403 | The token is valid but the user lacks permission for this project/action; no renewal is attempted. |
| `TAIGA_API_URL` contains `/api/v1` | Accepted: the bridge normalizes the URL before building API requests. |

## Security Recommendations

- Treat Taiga access and refresh tokens like passwords. They are only accepted through environment variables or the token file, never as MCP tool arguments.
- Do not commit `.env` files or token files. Both are ignored by `.gitignore`; prefer Docker secrets or your orchestrator's secret injection.
- Restrict the token file to `0600` and keep it on a dedicated volume. It is not encrypted by the bridge.
- Use a dedicated Taiga account with the least privileges needed, and re-authenticate (rather than sharing) tokens when a refresh token is revoked.
- Keep TLS verification enabled. The bridge never disables certificate verification; for a private CA, configure `REQUESTS_CA_BUNDLE`/`SSL_CERT_FILE` for your environment instead.
- Rotate tokens after any suspected exposure by logging out of the Taiga web session and deleting the persisted token file.

## Planned Features

The following features are planned for future releases:

- Session expiration and automatic cleanup
- Rate limiting for API calls
- Retry mechanism with exponential backoff
- Connection pooling

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/amazing-feature`)
3. Install development dependencies (`./install.sh --dev`)
4. Set up pre-commit hooks (`uv run pre-commit install`)
5. Make your changes
6. Commit your changes — pre-commit hooks will run linting and tests automatically
7. Push to the branch (`git push origin feature/amazing-feature`)
8. Open a Pull Request

## License

This project is licensed under the MIT License - see the LICENSE file for details.

## Acknowledgments

- [Taiga](https://www.taiga.io/) for their excellent project management platform
- [Model Context Protocol (MCP)](https://github.com/mcp-foundation/specification) for the standardized AI communication framework
- All contributors who have helped shape this project
