# SPDX-FileCopyrightText: 2025-present Chris Butler <chris@thebutlers.me>
#
# SPDX-License-Identifier: Apache-2.0
"""Rich consoles for tool output (stdout) and diagnostics (stderr)."""

from rich.console import Console

out = Console()
err = Console(stderr=True)
