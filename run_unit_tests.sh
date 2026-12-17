#!/bin/bash

# Run unit tests (integration tests require a real Taiga instance)
uv run pytest tests/ -m "not integration" -v
