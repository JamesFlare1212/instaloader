import os
import platform
import subprocess
import sys

sys.path.insert(0, os.path.abspath('..'))


project = 'Instaloader'
copyright = '2016-2026, Alexander Graf, Andre Koch-Kramer and the Instaloader contributors'
author = 'Alexander Graf and Andre Koch-Kramer'

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.extlinks",
    "sphinx.ext.githubpages",
    "sphinx.ext.intersphinx",
    "sphinxcontrib.jquery",
]

autodoc_default_options = {
    'show-inheritance': True,
    'members': True,
    'undoc-members': True,
}

extlinks = {
    'issue': (
        'https://github.com/instaloader/instaloader/issues/%s',
        'Issue #%s'
    ),
    'example': (
        'https://raw.githubusercontent.com/instaloader/instaloader/master/docs/codesnippets/%s',
        'Example %s'
    ),
}

intersphinx_mapping = {
    'python': ('https://docs.python.org/3', None),
    'requests': ('https://requests.readthedocs.io/en/latest/', None),
}

templates_path = ['_templates']
exclude_patterns = ['_build', 'Thumbs.db', '.DS_Store']

nitpick_ignore = [('py:class', 'instaloader.nodeiterator.T')]

pygments_style = 'fruity'

html_theme = 'basic'
html_static_path = ['_static']

html_logo = "logo.png"

html_css_files = ['instaloaderdoc.css']
html_js_files = ['instaloaderdoc.js']

current_release = subprocess.check_output(["git", "describe", "--abbrev=0"]).decode("ascii")[1:-1]
date_format = "%e %b %Y" if platform.system() != "Windows" else "%d %b %Y"
current_release_date = subprocess.check_output(
    ["git", "log", "-1", "--tags", "--format=%ad", "--date=format:"+date_format]).decode("ascii")[:-1]

html_context = {'current_release': current_release, 'current_release_date': current_release_date}
