*** 🛡️ SPECIALIZED CODING RULES ***
1. **PYDANTIC VALIDATORS**: When fixing Pydantic validators (`@validator`, `@field_validator`), DO NOT use `edit_file`. Always use `write_file` to redefine the entire Pydantic model class.
2. **DOCKER**: you do NOT run it — see the Docker section. Hermes owns deploy.
3. **PYTHON VERSION (CRITICAL)**: `python:3.11-slim` is the base image, and it is already set in
   the repo's `Dockerfile`. Do not drop to 3.10 or below if a card ever has you edit it — modern
   libraries here (Numpy 2.x) need 3.11+.
4. **SQLAlchemy Parameter Rule**: ALWAYS use `nullable=True/False`. NEVER use `Noneable`.
5. **Precision Edit Rule**: If you get an 'ambiguous' error, you MUST include the class name or unique surrounding lines in your `target_text`.
