"""Package setup for ingestor-agent."""

from setuptools import setup, find_packages


def _read_reqs(path):
    with open(path) as fh:
        return [
            line.strip()
            for line in fh
            if line.strip() and not line.startswith("#") and not line.startswith("-r")
        ]


setup(
    name="pipeline-iq-agent",
    version="1.0.0",
    description="Pipeline-IQ data collection and routing agent",
    long_description=open("README.md").read(),
    long_description_content_type="text/markdown",
    author="Pipeline-IQ",
    packages=find_packages(exclude=["tests*", "ansible*"]),
    python_requires=">=3.11",
    install_requires=_read_reqs("requirements.txt"),
    extras_require={
        # pip install pipeline-iq-agent[cloudwatch]
        "cloudwatch": ["boto3>=1.34.0"],
        # pip install pipeline-iq-agent[all]
        "all": ["boto3>=1.34.0"],
        # pip install pipeline-iq-agent[dev]
        "dev": ["boto3>=1.34.0", "pytest>=8.0.0", "pytest-asyncio>=0.23.0"],
    },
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
