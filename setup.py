from setuptools import setup, find_packages
from pathlib import Path
import re

# Read README for long description
readme_file = Path(__file__).parent / "README.md"
long_description = readme_file.read_text() if readme_file.exists() else ""

# Read version from src/pbi/__init__.py without importing the package
init_py = Path(__file__).parent / "src" / "pbi" / "__init__.py"
version_match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', init_py.read_text(), re.M)
if not version_match:
    raise RuntimeError("Unable to find __version__ in src/pbi/__init__.py")
version = version_match.group(1)

setup(
    name="pbi",
    version=version,
    author="Thibault Schowing",
    author_email="thibault.schowing@heig-vd.ch",
    description="Phage Bacteria Interactions (PBI) library for sequence retrieval and analysis",
    long_description=long_description,
    long_description_content_type="text/markdown",
    url="https://github.com/ThibaultSchowing/PBI",
    
    # Package discovery
    package_dir={"": "src"},  # Packages are under src/
    packages=find_packages(where="src"),  # Find all packages in src/
    
    # Python version requirement
    python_requires=">=3.8",
    
    # Dependencies
    # Every requirement carries an upper bound at the next incompatible
    # release. Without one, a fresh install resolves to whatever is newest:
    # DuckDB 2.x wheels, for instance, require AVX2 and abort with SIGILL on
    # CPUs that have only AVX, before a single test runs. The lower bounds say
    # what the code needs; the upper bounds say what it has been built and
    # tested against. Raise them deliberately, after a test run.
    install_requires=[
        # DuckDB 1.5.x is what every released database was written with.
        "duckdb>=1.0.0,<2.0.0",
        "pyfaidx>=0.7.0,<0.10.0",
        "pandas>=2.0.0,<3.0.0",
        "numpy>=1.24.0,<3.0.0",
        "biopython>=1.80,<2.0.0",
        # Added for workflow scripts compatibility
        "pyyaml>=6.0,<7.0",
        "aiohttp>=3.8.0,<4.0.0",
        "aiofiles>=23.0.0,<26.0.0",
        "requests>=2.28.0,<3.0.0",
    ],
    
    # Optional dependencies for development
    extras_require={
        "dev": [
            "pytest>=7.0,<10.0",
            "jupyter>=1.0,<2.0",
            "ipython>=8.0,<10.0",
        ],
        "analysis": [
            "matplotlib>=3.5,<4.0",
            "seaborn>=0.12,<0.14",
            "biopython>=1.80,<2.0.0",
            "numpy>=1.24.0,<3.0.0",
            "pyarrow>=14.0.0,<23.0.0",
            "scikit-learn>=1.3.0,<2.0.0",
        ],
        "ml": [
            "torch>=2.0.0,<3.0.0",
            "scikit-learn>=1.3.0,<2.0.0",
        ],
        # Public-dataset adapters (``pbi datasets``). Optional because only an
        # adapter whose deposit is a workbook needs it, and most are not.
        "datasets": [
            "openpyxl>=3.1.0,<4.0.0",
        ],
    },
    
    # Command-line scripts (optional)
    entry_points={
        "console_scripts": [
            "pbi=pbi.cli:main",
            "pbi-blast=pbi.cli:main",
        ],
    },
    
    # Classifiers for PyPI
    classifiers=[
        "Development Status :: 3 - Alpha",
        "Intended Audience :: Science/Research",
        "Topic :: Scientific/Engineering :: Bio-Informatics",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.8",
        "Programming Language :: Python :: 3.9",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
    ],
    
    # Include non-Python files
    include_package_data=True,
)
