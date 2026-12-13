import { Application } from "@hotwired/stimulus"
import InviteController from "./controllers/invite_controller.js"
import SearchController from "./controllers/search_controller.js"
import RestartController from "./controllers/restart_controller.js"
import SettingsController from "./controllers/settings_controller.js"
import ButtonsController from "./controllers/buttons_controller.js"
import CommunityController from "./controllers/community_controller.js"
import ViewController from "./controllers/view_controller.js"
import SnapshotController from "./controllers/snapshot_controller.js"
import WebcamsController from "./controllers/webcams_controller.js"
import SetupController from "./controllers/setup_controller.js"

const application = Application.start()
application.register("invite", InviteController)
application.register("search", SearchController)
application.register("restart", RestartController)
application.register("settings", SettingsController)
application.register("buttons", ButtonsController)
application.register("community", CommunityController)
application.register("view", ViewController)
application.register("snapshot", SnapshotController)
application.register("webcams", WebcamsController)
application.register("setup", SetupController)

// The favicon is the logo on the page: inlined once, not twice.
const logo = document.querySelector(".topbar__logo img")
const icon = document.querySelector("link[rel=icon]")
if (logo && icon) icon.href = logo.src
