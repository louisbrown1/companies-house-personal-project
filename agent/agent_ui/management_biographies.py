"""Person-bound professional biographies; website roles never imply borrower appointments."""

import hashlib

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class ManagementBiography(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=150)
    role: str = Field(min_length=2, max_length=200)
    excerpt: str = Field(min_length=50, max_length=6000)
    url: HttpUrl
    retrieved_at: str = Field(min_length=10, max_length=80)


def biography_rows(records):
    rows = {}
    for raw in records[:12]:
        bio = ManagementBiography.model_validate(raw)
        key = hashlib.sha256(f"{bio.url}|{bio.name}|{bio.role}".encode()).hexdigest()[:16]
        rows[key] = dict(
            id=f"management_bio_{key}",
            kind="research",
            metric="management_biography",
            url=str(bio.url),
            page=None,
            period=bio.retrieved_at,
            scope="scope unconfirmed",
            person=bio.name,
            published_role=bio.role,
            attribution="Corporate/group website biography; borrower role unverified",
            excerpt=f"{bio.name} — {bio.role}. Company-published biography: {bio.excerpt}",
        )
    return list(rows.values())


async def extract_biographies(page, retrieved_at):
    """Read already-present public biography panels, bound to their own named controls."""
    records = await page.locator(".biography-member").evaluate_all(
        """els => els.slice(0,12).flatMap(e => {
          const control = e.querySelector('a[aria-label]');
          const panel = e.querySelector('.biography__detail');
          const name = panel?.querySelector('h2')?.textContent.trim();
          const role = panel?.querySelector('.biography__designation')?.textContent.trim();
          const excerpt = panel?.querySelector('.biography__content')?.textContent.trim();
          const label = control?.getAttribute('aria-label') || '';
          if (!name || !role || !excerpt || excerpt.length < 50 || excerpt.length > 6000 ||
              !label.includes(name) || !label.includes(role) || !/biography/i.test(label)) return [];
          return [{name,role,excerpt}];
        })"""
    )
    return [
        ManagementBiography(**r, url=page.url, retrieved_at=retrieved_at).model_dump(mode="json")
        for r in records
    ]
