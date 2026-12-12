"""Features outside the compatibility policy: they may change or be removed in any release."""

from harnessed.plugin import Installable, InstallCommand

from .extensions import ExtensionAction, Extensions
from .packages import AptPackage, NpmTool, UvTool
from .provisioning import InstallableInfo, Installables, InstallMode

__all__ = [
    "AptPackage",
    "ExtensionAction",
    "Extensions",
    "InstallCommand",
    "InstallMode",
    "Installable",
    "InstallableInfo",
    "Installables",
    "NpmTool",
    "UvTool",
]
