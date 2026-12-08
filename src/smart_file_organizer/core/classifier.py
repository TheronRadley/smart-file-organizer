"""Extension-based file classification.

Classification never opens a file: the category is derived from the file name
only. Unknown or missing extensions fall into the ``Other`` category.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from smart_file_organizer.config import (
    DEFAULT_CATEGORIES,
    OTHER_CATEGORY,
    CategoryRule,
    Settings,
    folder_name_for,
)

# Send warnings from this file to the app’s log.
logger = logging.getLogger(__name__)


# Keep the chosen category and destination folder together.
@dataclass(frozen=True)
class Classification:
    category: str
    folder: str


def extension_of(name: str) -> str:
    """Return the lower-case extension of a file name without the dot ("" if none)."""
    # Take the part after the last dot, remove the dot, and ignore letter case.
    return os.path.splitext(name)[1][1:].lower()


class Classifier:
    """Maps file names to categories and category names to destination folders."""

    def __init__(
        self,
        rules: Iterable[CategoryRule] = DEFAULT_CATEGORIES,
        *,
        extension_overrides: Mapping[str, str] | None = None,
        folder_overrides: Mapping[str, str] | None = None,
    ) -> None:
        # These lookups remember known categories and the file endings assigned to them.
        self._categories: dict[str, CategoryRule] = {}
        self._extension_to_category: dict[str, str] = {}
        # Always include Other, which receives files with no known ending.
        for rule in (*rules, OTHER_CATEGORY):
            self._categories[rule.name] = rule
            # If rules share an ending, keep the first category that claimed it.
            for extension in rule.extensions:
                self._extension_to_category.setdefault(extension.lower().lstrip("."), rule.name)

        # User choices replace the default category for an ending when valid.
        for extension, category in (extension_overrides or {}).items():
            # Treat upper and lower case alike and accept an ending with or without a dot.
            normalised = extension.lower().lstrip(".")
            if category in self._categories and normalised:
                self._extension_to_category[normalised] = category
            else:
                # Ignore a blank ending or a category that does not exist.
                logger.warning("Ignoring extension override %s -> %s", extension, category)

        # Choose the destination folder for each category, including user choices.
        self._folders: dict[str, str] = {
            name: folder_name_for(name, rule.folder, dict(folder_overrides or {}))
            for name, rule in self._categories.items()
        }

    @classmethod
    def from_settings(cls, settings: Settings) -> Classifier:
        # Start with the built-in rules and apply the saved choices.
        return cls(
            DEFAULT_CATEGORIES,
            extension_overrides=settings.extension_overrides,
            folder_overrides=settings.category_folders,
        )

    def has_same_rules(self, other: Classifier) -> bool:
        """Compare the effective extension and destination rules of two snapshots."""
        # Compare the rules that actually affect where files will go.
        return self._extension_to_category == other._extension_to_category and self._folders == other._folders

    @property
    def category_names(self) -> list[str]:
        # Return a new list so callers cannot change the stored lookup.
        return list(self._categories)

    def folder_for_category(self, category: str) -> str:
        # Look up the saved destination for this known category.
        return self._folders[category]

    def managed_folder_names(self) -> set[str]:
        """Folder names this classifier may create, in case-folded form."""
        # Ignore differences in letter case when recognizing folders managed by the app.
        return {folder.casefold() for folder in self._folders.values()}

    def category_for_name(self, file_name: str) -> str:
        # Unknown or missing endings go into Other.
        return self._extension_to_category.get(extension_of(file_name), OTHER_CATEGORY.name)

    def classify(self, file_name: str) -> Classification:
        # Find the category first, then return its matching destination folder.
        category = self.category_for_name(file_name)
        return Classification(category=category, folder=self._folders[category])
