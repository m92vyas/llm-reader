from setuptools import setup, find_packages

setup(
    name="llm-reader",
    version="1.2.0",
    license="MIT License",
    author="Maharishi Vyas",
    author_email="maharishi92vyas@gmail.com",
    packages=find_packages("src"),
    package_dir={"": "src"},
    url="https://github.com/m92vyas/llm-reader.git",
    keywords="url to llm ready input text",
    install_requires=[
        "beautifulsoup4>=4.12.0",
        "lxml>=5.0.0",
        "inscriptis>=2.5.0",
        "minify_html>=0.15.0",
        "pyyaml>=6.0",
        "curl_cffi>=0.7.0",
        "markdownify>=0.13.0",
        "playwright>=1.45.0",
    ],
    extras_require={
        "stealth": ["patchright>=1.45.0"],
        "server": ["fastapi>=0.115.0", "uvicorn[standard]>=0.30.0"],
        "all": ["patchright>=1.45.0", "fastapi>=0.115.0", "uvicorn[standard]>=0.30.0"],
    },
    entry_points={
        "console_scripts": [
            "llm-reader-server=url_to_llm_text.server:main",
        ],
    },
    include_package_data=True,
)
