import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"
import { USER_ID_HELP, communityRequest, person, userPicker } from "../lib/community.js"

// The Servers & users page: the servers Mooncord is on with their notification channels, and who may do
// what (controllers, Mooncord admins as users and roles, private notifications). Every change is saved at
// once into Mooncord's data. Without a running Mooncord there are only IDs, and no servers to leave.
export default class extends Controller {
  connect() {
    this.loaded = false
    if (!this.element.hidden) this.show()  // opened at #servers: the view showed it before this connected
  }

  // When the page is shown (view controller): load it the first time, and again when asked.
  async show() {
    if (this.loaded) return
    this.loaded = true
    this.element.replaceChildren(h("div.card.card--loading", { "aria-hidden": "true" }, h("span.skeleton.skeleton--block")))
    try {
      this.render(await communityRequest())
    } catch (error) {
      this.loaded = false
      this.element.replaceChildren(h("p.notice.notice--page", { role: "alert" }, error.message))
    }
  }

  async change(body, message) {
    try {
      const result = await communityRequest(body)
      if (result.error) return this.toast(result.error, "error")
      this.render(result)
      this.toast(message, "ok")
    } catch (error) {
      this.toast(error.message, "error")
    }
  }

  toast(message, tone) {
    this.dispatch("toast", { detail: { message, tone } })
  }

  render(view) {
    this.view = view
    this.element.replaceChildren(
      h("div.community__column", {},
        this.card("servers", "Servers", "server", "Where Mooncord is, and where it posts the print status.", this.servers(view))),
      h("div.community__column", {},
        this.card("controllers", "Controllers", "shield", "Who may do everything with Mooncord, on every server.",
          this.people("controllers", view.controllers, "No controller yet: nobody can use the admin commands. Add yourself.")),
        this.card("admins", "Mooncord admins", "group", "Who may use the commands for admins, like /admin and the custom buttons for admins.",
          this.admins(view)),
        this.card("notify", "Private notifications", "bell", "Who gets the print status as a direct message (/notifyme).",
          this.people("notify", view.notify, "Nobody yet."))))
    if (this.focusList) this.element.querySelector(`[data-list="${this.focusList}"]`)?.focus()
    this.focusList = null
  }

  card(id, title, iconName, description, body) {
    return h("section.card.group", { id: `community-${id}` },
      h("header.group__head", {}, h("span.group__icon", {}, icon(iconName)),
        h("div.group__heading", {}, h("h2.card__title", {}, title), h("p.card__text", {}, description))),
      h("div.community__body", {}, body))
  }

  // -- servers -----------------------------------------------------------------------------------------------

  servers(view) {
    const parts = []
    if (!view.online) {
      parts.push(h("p.notice.notice--empty", {}, "Start Mooncord to see its servers, their channels and everyone's names."))
    } else if (!view.guilds.length) {
      parts.push(h("p.notice.notice--empty", {}, "Mooncord is on no server yet."))
    }
    parts.push(h("div.servers", {}, view.guilds.map((guild) => this.server(guild, view.online))))
    if (view.online && view.invite_url) {
      parts.push(h("a.button.button--outlined", { href: view.invite_url, target: "_blank", rel: "noopener" },
        icon("plus"), view.guilds.length ? "Add to another server" : "Add to a server"))
    }
    return parts
  }

  server(guild, online) {
    const name = guild.name || `Server ${guild.id}`
    const byId = Object.fromEntries(guild.channels.map((channel) => [channel.id, channel]))
    const chosen = guild.broadcast.map((id) => byId[id] || { id, name: online ? "deleted channel" : id, missing: true })
    const open = this.picking === guild.id
    return h("div.server", {},
      h("div.server__head", {},
        guild.icon ? h("img.server__icon", { src: guild.icon, alt: "", width: 36, height: 36 })
          : h("span.server__icon.server__icon--letter", {}, name.slice(0, 1).toUpperCase()),
        h("span.server__text", {}, h("strong", {}, name), h("span", {}, online
          ? `${guild.members} members · ${guild.channels.length} ${guild.channels.length === 1 ? "channel" : "channels"} Mooncord can post in`
          : guild.id)),
        online ? h("button.button.button--text.server__leave", { type: "button", onclick: () => this.leave(guild) }, "Leave") : null),
      h("span.server__label", {}, "Print status goes to"),
      h("div.channel-chips", {},
        chosen.length ? chosen.map((channel) => h(channel.missing ? "span.input-chip.input-chip--missing" : "span.input-chip",
          { title: channel.category ? `${channel.category} › #${channel.name}` : `#${channel.name}` },
          h("span.input-chip__hash", {}, "#"), channel.name,
          h("button.input-chip__remove", { type: "button", "aria-label": `Stop posting in #${channel.name}`,
            onclick: () => this.toggleChannel(guild, channel, false) }, icon("close"))))
          : h("span.channel-chips__none", {}, "No channel: this server gets no status posts."),
        online && guild.channels.length ? h(open ? "button.button.button--tonal.channel-chips__choose" : "button.button.button--text.channel-chips__choose",
          { type: "button", "aria-expanded": String(open), onclick: () => this.pick(open ? null : guild.id) },
          icon(open ? "check" : "plus"), open ? "Done" : "Choose channels") : null),
      open ? this.picker(guild) : null)
  }

  // The channel picker of one server: a search field and the channels by category, in Discord's order.
  picker(guild) {
    const on = new Set(guild.broadcast)
    const search = h("input", { type: "search", placeholder: "Search channels", "aria-label": "Search channels",
      value: this.query || "", oninput: () => {
        this.query = search.value
        filter()
      },
      onkeydown: (event) => {
        if (event.key === "Escape") this.pick(null)
        if (event.key === "Enter") list.querySelector(".channel-row:not([hidden])")?.click()
      } })
    const rows = []
    const groups = []
    for (const channel of guild.channels) {
      let group = groups.at(-1)
      if (!group || group.name !== channel.category) groups.push(group = { name: channel.category, rows: [] })
      const row = h(on.has(channel.id) ? "button.channel-row.is-on" : "button.channel-row", {
        type: "button", role: "menuitemcheckbox", "aria-checked": String(on.has(channel.id)),
        onclick: () => this.toggleChannel(guild, channel, !on.has(channel.id)) },
        h("span.channel-row__hash", {}, "#"), h("span.channel-row__name", {}, channel.name),
        h("span.channel-row__check", {}, icon("check")))
      row.dataset.name = channel.name.toLowerCase()
      rows.push(row)
      group.rows.push(row)
    }
    const empty = h("p.channel-picker__empty", { hidden: true }, "No channel by that name.")
    const list = h("div.channel-picker__list", { role: "menu", onscroll: () => { this.scroll = list.scrollTop } },
      groups.map((group) => {
        const section = h("div.channel-group", {},
          group.name ? h("span.channel-group__name", {}, group.name) : null, group.rows)
        group.section = section
        return section
      }), empty)
    const filter = () => {
      const query = (this.query || "").trim().toLowerCase().replace(/^#/, "")
      for (const row of rows) row.hidden = Boolean(query) && !row.dataset.name.includes(query)
      for (const group of groups) group.section.hidden = group.rows.every((row) => row.hidden)
      empty.hidden = rows.some((row) => !row.hidden)
    }
    filter()
    requestAnimationFrame(() => {
      list.scrollTop = this.scroll || 0
      if (this.focusSearch) search.focus()
    })
    return h("div.channel-picker", {}, h("div.channel-picker__search", {}, icon("search"), search), list)
  }

  pick(guildId) {
    this.picking = guildId
    this.query = ""
    this.scroll = 0
    this.focusSearch = Boolean(guildId)
    this.render(this.view)
  }

  toggleChannel(guild, channel, on) {
    this.focusSearch = false
    this.change({ channel: { guild: guild.id, channel: channel.id, on } },
      on ? `Status posts go to #${channel.name} now.` : `No more status posts in #${channel.name}.`)
  }

  leave(guild) {
    if (!confirm(`Mooncord leaves ${guild.name}. To come back it has to be invited again.`)) return
    this.change({ leave: guild.id }, `Mooncord left ${guild.name}.`)
  }

  // -- users -----------------------------------------------------------------------------------------------------

  people(list, items, empty) {
    return [
      items.length ? h("div.people", {}, items.map((item) => person(item, () => this.remove(list, item, items.length))))
        : h("p.notice.notice--empty", {}, empty),
      this.userField(list, items),
    ]
  }

  userField(list, items) {
    const ids = new Set(items.map((item) => item.id))
    const picker = userPicker({ placeholder: "Find a member, or paste a user ID", has: (id) => ids.has(id),
      onAdd: (id) => {
        this.focusList = list
        this.change({ list, add: id }, "Added.")
      } })
    picker.dataset.list = list
    return [picker, h("p.field__help", {}, USER_ID_HELP)]
  }

  remove(list, item, count) {
    const last = list === "controllers" && count === 1 ? " Nobody could use the admin commands any more." : ""
    if (list === "controllers" && !confirm(`Remove ${item.name || item.id} as controller?${last}`)) return
    this.change({ list, remove: item.id }, "Removed.")
  }

  admins(view) {
    const roles = Object.fromEntries(view.guilds.flatMap((guild) => guild.roles.map((role) => [role.id, { ...role, guild: guild.name }])))
    const chosen = new Set(view.admin_roles.map((role) => role.id))
    const choices = Object.values(roles).filter((role) => !chosen.has(role.id))
    const select = h("select", { "aria-label": "Role" }, h("option", { value: "" }, "Pick a role…"),
      choices.map((role) => h("option", { value: role.id }, view.guilds.length > 1 ? `${role.name} (${role.guild})` : role.name)))
    return [
      h("span.server__label", {}, "Users"),
      ...this.people("admin_users", view.admin_users, "No admin users."),
      h("span.server__label", {}, "Roles"),
      view.admin_roles.length ? h("div.people", {}, view.admin_roles.map((role) =>
        person(role, () => this.change({ list: "admin_roles", remove: role.id }, "Removed."), roles[role.id]?.colour || "var(--primary)")))
        : h("p.notice.notice--empty", {}, "No admin roles."),
      view.online && choices.length
        ? h("div.macro-add", {}, h("div.select", {}, select), h("button.button.button--tonal", { type: "button",
          onclick: () => select.value && this.change({ list: "admin_roles", add: select.value }, "Added.") }, icon("plus"), "Add"))
        : h("p.field__help", {}, view.online ? "Every role of Mooncord's servers is an admin role." : "Start Mooncord to pick roles."),
    ]
  }
}
