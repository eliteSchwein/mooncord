import discord

from .database import MooncordDatabase, ids

PUBLIC = {"status", "info", "get_user_id"}
GUILD_ADMIN = PUBLIC | {"editchannel"}
BOT_ADMIN = GUILD_ADMIN | {
    "emergency_stop", "fileinfo", "history", "listgcodes", "listlogs", "listtimelapses",
    "notify", "power", "printjob", "restart", "systeminfo", "temp",
}


class Permissions:
    def __init__(self, database: MooncordDatabase, sections: dict) -> None:
        self.database = database
        self.sections = sections

    def allows(self, command: str, user: discord.User | discord.Member, kind: str = "command") -> bool:
        section = self.sections.get(f"{kind} {command}", {})
        users = ids(section.get("users", "*" if kind == "command" and command in PUBLIC else []))
        if "*" in users:
            return True
        settings = self.database.data["permissions"]
        user_id = str(user.id)
        if user_id in ids(settings.get("controllers")) or user_id in users:
            return True

        roles = {str(role.id) for role in getattr(user, "roles", ())}
        if roles & ids(section.get("roles")):
            return True
        if _enabled(section, "guild_admin", kind == "command" and command in GUILD_ADMIN):
            if getattr(user, "guild_permissions", discord.Permissions.none()).administrator:
                return True
        if _enabled(section, "bot_admin", kind == "command" and command in BOT_ADMIN):
            admins = settings["admins"]
            return user_id in ids(admins.get("users")) or bool(roles & ids(admins.get("roles")))
        return False


    def is_admin(self, user: discord.User | discord.Member) -> bool:
        """Controllers and Mooncord administrators (the TypeScript isBotAdmin/isController checks)."""
        settings = self.database.data["permissions"]
        admins = settings["admins"]
        user_id = str(user.id)
        roles = {str(role.id) for role in getattr(user, "roles", ())}
        return (
            user_id in ids(settings.get("controllers"))
            or user_id in ids(admins.get("users"))
            or bool(roles & ids(admins.get("roles")))
        )


def _enabled(section: dict, key: str, default: bool) -> bool:
    value = section.get(key)
    return default if value is None else str(value).lower() == "true"
