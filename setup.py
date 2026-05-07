"""Package setup for ingestor-agent."""

from setuptools import setup, find_packages

with open("requirements.txt") as fh:
    install_requires = [
        line.strip()
        for line in fh
        if line.strip() and not line.startswith("#")
    ]

setup(
    name="ingestor-agent",
    version="0.1.0",
    description="Pipeline-IQ data collection and routing agent",
    long_description=open("README.md").read(),
    long_description_content_type="text/markdown",
    author="Pipeline-IQ",
    packages=find_packages(exclude=["tests*", "ansible*"]),
    python_requires=">=3.11",
    install_requires=install_requires,
    entry_points={
        "console_scripts": [
            "ingestor=ingestor_cli._cli:main",
        ],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
    ],
)
