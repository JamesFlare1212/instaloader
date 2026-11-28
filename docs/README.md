# Instaloader Documentation

Build this checkout for the Camoufox branch documentation. The [hosted manual](https://instaloader.github.io/) describes upstream Instaloader.

## Build

The documentation is created with [Sphinx](http://www.sphinx-doc.org/). To build it, use (in the top-level directory
of a checkout with release tags):

```sh
pipenv sync --dev
pipenv run python -m pip install .
pipenv run make -C docs html
```
