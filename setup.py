from pathlib import Path

from setuptools import find_packages, setup

setup(
    name="smartestimates",
    version="2.0.0",
    description="Point-in-time SmartEstimate-style consensus with an industry vs firm-specific skill decomposition",
    long_description=Path("docs/smartestimates.md").read_text(encoding="utf-8"),
    long_description_content_type="text/markdown",
    packages=find_packages(exclude=["tests", "tests.*"]),
    python_requires=">=3.10",
    install_requires=["numpy>=1.24", "pandas>=2.2", "scipy>=1.10"],
    extras_require={
        "snowflake": ["snowflake-connector-python[pandas]>=3.0"],
        "yaml": ["pyyaml>=6.0"],
        "parquet": ["pyarrow>=14"],
        "dev": ["pytest>=7.0"],
    },
    entry_points={"console_scripts": ["smartestimates=smartestimates.cli:main"]},
)
