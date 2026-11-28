# CLAUDE.md

These rules override your default behavior. Follow them exactly. Do not substitute habitual patterns (e.g. defensive coding, common style) when they conflict with what is written here.

## Shell command permissions

Run the following without asking for permission:
- Any `.venv/bin/python manage.py <anything>`
- Any `.venv/bin/python -m pytest <anything>`
- Any `.venv/bin/pytest <anything>`
- Any `.venv/bin/playwright <anything>`
- Any `.venv/bin/python -m flake8 <anything>`
- Any `.venv/bin/pip` command **except** `install`

Always ask before running `.venv/bin/pip install`, `poetry add`, `poetry install`, `poetry update` or `poetry lock`.

Dependencies are managed with Poetry (virtualenv in `.venv/`): `pyproject.toml` and the hash-pinned `poetry.lock` replace `requirements.txt`.

---

All coding rules are mandatory. Do not override or ignore a rule based on your own judgment. If following one rule appears to conflict with another, or would produce code you believe is wrong or redundant, ask for clarification before changing or skipping the rule.

When unsure whether a rule applies, or whether to prioritize one rule over another, ask instead of deciding yourself.

---

## Django exception

Django enforces its own conventions (snake_case, ORM patterns, template syntax, admin registration, etc.). Django convention takes precedence over the rules below in the following files:

- `models.py` and all model field definitions
- `migrations/`
- `views.py`
- `urls.py`
- `admin.py`
- `management/` and `management/commands/`
- `templates/`
- `templatetags/`
- `settings.py`

All other Python files follow the rules below without exception.

---

## Python rules

- Line length must not exceed 130 characters
- When implementing a new feature, first check if any existing code can be reused or slightly modified. If a function can be refactored to include an optional parameter, prefer that over writing a new function with mostly the same logic
- Avoid type hints in variables and function signatures
- All code should be written in camelCase and not snake_case (except Django-specific files listed above)
- All imports should be at the top of the file. The only exception is if doing so would cause a circular import
- Comments should be inline, unless this causes the line length to exceed 130 characters:
  `answer = a + c  # compute the sum` instead of a standalone comment line above
- All new code should be terse, but human-readable
- All new code should be documented with comments and docstrings so that the next developer can easily understand what's happening
- Don't introduce new dependencies unless absolutely necessary. If a new pip-installable dependency is introduced, add it with `poetry add` immediately (never create `requirements.txt`)
- All tests live in `tests/`; all data (databases, caches, etc.) lives in `DataFiles/`
- All changes should be consistent with the existing style in the codebase. This applies to both code style and UI style — don't add new UI styling that is inconsistent with what's already there
- All unused variables (including unused function parameters) should have names that start with an underscore
- Create new variables only when it helps readability or reduces replicated logic. Otherwise generate concise code so that more logic is visible on a single page
- If a function has an optional parameter whose use improves computational complexity or makes the implementation more terse, use it
- Don't be unnecessarily defensive — if a variable is already of a certain type, there's no need to cast it again
- Minimize the use of conditional statements if prior logic guarantees that the condition will always pass
- When using if-elif-else blocks, order the blocks by least complex logic first — if the if-block contains complex logic and the else-block contains simple logic, invert the condition to handle the simpler case first
- Use early returns, breaks, and continues when possible to make the code more terse
- Minimize the number of nested scopes wherever possible to improve readability
- Use list comprehensions, generator expressions, and other concise syntax wherever possible
- Use `obj.attr`-style attribute access instead of `obj['attr']`-style wherever possible. For dicts, continue to use the latter
- When implementing a new feature, use the least complex code possible
- Prefer using the ternary operator instead of the `or` operator for falsy values
- When importing from another module or package, import the module/package name rather than individual functions or attributes
- Prioritize functionality over elegance of the interface

---

## Streamlit

- Session keys should also be in camelCase
- Use `st` as the monicker for referring to streamlit, so `import streamlit as st` and use `st.`

---

## Example: how to import

Instead of:
```python
from utils import bar, foo

foo(...)
bar(...)
```

Do this:
```python
import utils

utils.foo(...)
utils.bar(...)
```

---

## Example: function with optional argument

Instead of this:
```python
def total3(a, b, c):
    return a + b + c
```

Do this:
```python
def total(a, b, c=0):
    return a + b + c
```

---

## Example: reusing a variable over its lifecycle

Instead of:
```python
numberStr = input("Enter a number: ")
try:
    numberFloat = float(numberStr)
except ValueError:
    print("invalid input")
    sys.exit()

numberInt = int(numberFloat)
print(f"the number is {numberInt}")
```

Do this:
```python
number = input("Enter a number: ")
try:
    number = float(number)
except ValueError:
    print("invalid input")
    sys.exit()

number = int(number)
print(f"the number is {number}")
```

---

## Example: ternary operator instead of `or` for falsy values

Instead of:
```python
myVar = a or ''
```

Do this:
```python
myVar = a if a is not None else ''
```

And instead of:
```python
myVar = getattr(obj, "attr", None) or ""
```

Do this:
```python
myVar = getattr(obj, "attr", "")
```

---

## Docstrings

For longer functions:
```python
def foo(a, b, c):
    """
    [explain what the function does]
    :param a: str. explain this parameter
    :param b: int. explain this parameter
    :param c: list of (int or str) or None. explain this parameter
    :return: int. The sum of the input parameters.
    """
```

For short or one-off functions, a single-line docstring is fine — opening triple quotes are not on their own line:
```python
def foo(a, b, c):
    """[explain what the function does]"""
```

---

## Example: early return, continue, break

```python
def foo(L):
    """[documentation]"""
    for n in L:
        if not n % 2:
            continue
        if n > 10:
            return n
    return None
```

Use `break` similarly for early termination.

---

## Example: simpler logic in if-block

Instead of:
```python
if [condition]:
    [line 1]
    [line 2]
    [line 3]
    [line 4]
    [line 5]
else:
    [line 1]
    [line 2]
```

Do this:
```python
if [inverted condition]:
    [line 1]
    [line 2]
else:
    [line 1]
    [line 2]
    [line 3]
    [line 4]
    [line 5]
```

---

## Multiline vs single-line function calls

Single-line — no spaces around `=`, no trailing comma:
```python
r = foo(a, b=2, c=3)
```

Multiline — first argument on the same line as the function name, subsequent arguments aligned under it, spaces around `=`, trailing comma on the last argument:
```python
r = foo(a,
        b = 2,
        c = 3,
        )
```

---

## Variable names

- The variable returned from a function is always called `answer`. If the return value is computed directly in the return statement, no named variable is needed:

```python
def total(a, b):
    return a + b  # acceptable — no need for `answer`
```

- When reading a file: path is `infilepath`, open file object is `infile`
- When writing a file: path is `outfilepath`, open file object is `outfile`
- When catching exceptions, always capture as `e`, e.g. `except IndexError as e`

---

## f-strings

Always use f-strings instead of string concatenation, `%`-formatting, or `.format()`:

```python
# Do this
s = f"asdf{a}"
print(f"asdf {a} {b}")

# Not this
s = "asdf" + str(a)
print("asdf %s %s" % (a, b))
```

When including the variable name in a printed or logged string, use `{var = }` syntax:

```python
# Do this
print(f"{a = }")

# Not this
print(f"a = {a}")
```
