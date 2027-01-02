"""Everything the paper crawler knows about Sci-Hub, in one file (ADR 0015).

Off unless SCIHUB_ENABLED is set: whether using it is legal, and acceptable to the
institution running the instance, is the operator's call, not a default. The crawler works
without this file. retrieval/scihub.py is the same for the paper tools.
"""
import os
from pathlib import Path

import requests

# Sci-Hub mirrors (use responsibly, check legal status in your jurisdiction)
# These domains change frequently - update as needed
MIRRORS = [
    "https://www.wellesu.com",
    "https://sci-hub.st",
    "https://sci-hub.ru",
    "https://sci-hub.ee",
    "https://sci-hub.wf",
]


def enabled() -> bool:
    return os.environ.get("SCIHUB_ENABLED", "").strip().lower() in ("1", "true", "yes")


def download(doi: str, output_path: Path, user_agent: str) -> bool:
    """Download paper from Sci-Hub."""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        print("    [ERROR] BeautifulSoup not installed: pip install beautifulsoup4")
        return False

    for mirror in MIRRORS:
        try:
            # Request the Sci-Hub page
            url = f"{mirror}/{doi}"
            response = requests.get(
                url,
                headers={"User-Agent": user_agent},
                timeout=30
            )

            if response.status_code != 200:
                print(f"    [WARNING] Sci-Hub mirror {mirror} returned status {response.status_code}")
                continue

            # Parse the page to find the PDF iframe
            soup = BeautifulSoup(response.text, "html.parser")

            # Find PDF URL in iframe or embed
            pdf_url = None
            iframe = soup.find("iframe", {"id": "pdf"})
            if iframe and iframe.get("src"):
                pdf_url = iframe["src"]
            else:
                embed = soup.find("embed", {"type": "application/pdf"})
                if embed and embed.get("src"):
                    pdf_url = embed["src"]

            if not pdf_url:
                # Try to find any PDF link
                for a in soup.find_all("a", href=True):
                    if ".pdf" in a["href"]:
                        pdf_url = a["href"]
                        break

            if not pdf_url:
                print(f"    [WARNING] Sci-Hub mirror {mirror} returned page but no PDF link found")
                continue

            # Handle relative URLs
            if pdf_url.startswith("//"):
                pdf_url = "https:" + pdf_url
            elif pdf_url.startswith("/"):
                pdf_url = mirror + pdf_url

            # Download the PDF
            pdf_response = requests.get(
                pdf_url,
                headers={"User-Agent": user_agent},
                timeout=60,
                stream=True
            )
            pdf_response.raise_for_status()

            with open(output_path, "wb") as f:
                for chunk in pdf_response.iter_content(chunk_size=8192):
                    f.write(chunk)

            print(f"    [OK] Downloaded from Sci-Hub: {doi}")
            return True

        except requests.exceptions.RequestException as e:
            print(f"    [WARNING] Sci-Hub mirror {mirror} failed: {e}")
            continue

    return False
