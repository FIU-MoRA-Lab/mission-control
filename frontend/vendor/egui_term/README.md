# Vendored egui_term

Source: https://github.com/kemokempo/egui_term
Commit: `31bbc7ab8503c9518fcee5717cfa29011e59f451`
License: MIT (see LICENSE).

This copy contains the upstream library source, without its example workspace.
Local changes:

- Pin egui to 0.36.2, matching Rerun and the application.
- Accept per-shell environment variables in BackendSettings and pass them to Alacritty.
- Give the widget a stable interaction ID, retain click-to-focus, and lock Tab/arrows
  to the terminal. Keyboard input works while the pointer is outside the terminal.
- Consume handled keyboard events before other widgets process them.
- Honor bracketed-paste mode when pasting text into terminal applications.
- Forward only shell-exit events to the application, avoiding an unbounded queue
  of output wakeups while the drawer is hidden. Output still requests a repaint.
- Exit the event subscriber cleanly when its channel closes.

Alacritty owns the PTY, parsing, scrollback, resizing, and shell shutdown. No vehicle
commands or SDK implementation belong in this library.
