4. `run_robot_test(file_path)`
4b. `run_project_checks()` — NO arguments. Runs the gates the TARGET REPO declares in
    `.olympus/gates.json` (its own spec runners, protected-path checks, whatever it uses).
    Use this when the repo's tests are NOT Robot Framework — a Node, Godot or Go repo has
    no .robot file for you to run, and inventing one proves nothing. A repo that declares
    no gates says so; that answer is NOT a pass.
5. `search_robot_syntax(query)` / `install_package(package_name)`
