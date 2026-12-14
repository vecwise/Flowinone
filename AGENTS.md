## Python Environment

- This project uses the existing Conda environment named `py3.11`.
- Run Python commands with `conda run -n py3.11 ...` or activate it with `conda activate py3.11`.
- Do not create `venv`, `.venv`, or temporary project Python environments.
- Do not use the system Python for installation, testing, or running Flowinone.
- Install project Python dependencies into `py3.11`.

## UI Scope

- Flowinone currently targets desktop browsing only.
- Design and verify against desktop windows (1280×900 and 1440×900), using mouse and keyboard.
- Do not add mobile layouts, phone breakpoints, touch-specific requirements, or mobile acceptance tests unless the user explicitly reintroduces that scope.
- Do not modify `DESIGN.md` unless the user explicitly instructs you to do so.

## User-reported regressions

- Treat each user-reported failure, including follow-up messages and screenshots from manual testing, as a regression case. Include it in CI in the same change without waiting for another request.
- Reproduce the action and assert the observable result. Extend an existing test when possible. If it already catches the failure, verify that the test runs in CI and record the mapping in `docs/regressions.md`.
- Use isolated fixtures with synthetic data. Never commit private URLs, personal files, live databases or session transcripts. For browser issues, exercise the desktop flow with Playwright at both supported sizes.
- Run the regression before and after the fix when reproducible. Confirm pytest or Node discovers it in the push and pull request workflow. Do not skip a failing regression or weaken the expected behavior to make CI pass.
- For behavior requiring a real account, device or external service, automate the deterministic part and document the remaining manual steps and reason in `docs/regressions.md`. Report any unverified part to the user.
