from lumileaf.ui.settings import open_settings
from lumileaf.ui.model_controls import fill_model_combo, model_groups
from lumileaf.services.profiles import active_profile


class SettingsPageMixin:
    def refresh_models(self):
        if self.model_selector is not None:
            fill_model_combo(self.model_selector, model_groups(self.profile_config), self.profile_config["active_id"])
            self.model_selector.setPlaceholderText("请配置模型")
        if self.research_workspace is not None:
            self.research_workspace.refresh_models()

    def select_model(self, index):
        identifier = self.model_selector.itemData(index)
        if not identifier: return
        previous = self.profile_config["active_id"]
        self.profile_config["active_id"] = identifier
        try: self.library.save_config(dict(self.library.config(), **self.profile_config))
        except Exception as exc:
            self.profile_config["active_id"] = previous; self.refresh_models(); self.error(str(exc)); return
        self.config = active_profile(self.profile_config)

    def settings(self):
        return open_settings(self)
