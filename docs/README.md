# Instaloader Documentation

This directory contains sources for the Instaloader documentation.

The documentation is hosted at:
https://instaloader.github.io/

## Build

The documentation is created with [Sphinx](http://www.sphinx-doc.org/). To build it, use (in the top-level directory
of a checkout with release tags):

```sh
pipenv sync --dev
pipenv run python -m pip install .
pipenv run make -C docs html
```
