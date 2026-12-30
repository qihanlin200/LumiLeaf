import unittest
from lumileaf.services.profiles import normalize_profiles, new_profile, active_profile, export_profiles, import_profiles


class ProfileTests(unittest.TestCase):
    def test_legacy_keeps_key_account(self):
        config = normalize_profiles({'endpoint': 'https://example.org/v1', 'model': 'legacy-model'})
        self.assertEqual(active_profile(config)['key_account'], 'api')
        self.assertEqual(active_profile(config)['model'], 'legacy-model')

    def test_unique_keys_and_active_fallback(self):
        first, second = new_profile(), new_profile()
        self.assertNotEqual(first['key_account'], second['key_account'])
        config = normalize_profiles({'profiles': [first, second], 'active_id': 'missing'})
        self.assertEqual(active_profile(config)['id'], first['id'])

    def test_portable_export_import_omits_keys_by_default(self):
        first, second = new_profile(), new_profile()
        first.update(name='主要', endpoint='http://localhost:8000/v1', model='local')
        second.update(name='备用', endpoint='https://example.org/v1', model='remote')
        document = export_profiles({'profiles': [first, second], 'active_id': second['id']})
        self.assertNotIn('api_key', str(document))
        self.assertNotIn(first['id'], str(document))
        self.assertNotIn('key_account', str(document))
        profiles, active_id, secrets = import_profiles(document)
        self.assertNotIn('max_input_chars', profiles[0])
        self.assertEqual(active_id, profiles[1]['id'])
        self.assertNotEqual(profiles[0]['id'], first['id'])
        self.assertEqual(secrets, {})

    def test_portable_export_can_include_explicit_keys(self):
        profile = new_profile()
        document = export_profiles({'profiles': [profile], 'active_id': profile['id']}, {profile['id']: 'example-secret'})
        profiles, active_id, secrets = import_profiles(document)
        self.assertEqual(secrets[active_id], 'example-secret')
        self.assertNotEqual(profiles[0]['key_account'], profile['key_account'])

    def test_old_input_limit_is_ignored_when_importing(self):
        profile = new_profile()
        document = export_profiles({'profiles': [profile], 'active_id': profile['id']})
        document['profiles'][0]['max_input_chars'] = 50000
        profiles, _, _ = import_profiles(document)
        self.assertNotIn('max_input_chars', profiles[0])
        self.assertNotIn('max_input_chars', export_profiles({'profiles': profiles, 'active_id': profiles[0]['id']})['profiles'][0])

    def test_window_survives_migration_and_portable_roundtrip(self):
        config = normalize_profiles(dict(model="test", context_window=131072, max_output_tokens=8192))
        document = export_profiles(config)
        profiles, _, _ = import_profiles(document)
        self.assertEqual(profiles[0]["context_window"], 131072)
        self.assertEqual(profiles[0]["max_output_tokens"], 8192)
        for value in (True, 0, -1, "long"):
            document["profiles"][0]["context_window"] = value
            with self.assertRaises(ValueError):
                import_profiles(document)

    def test_import_rejects_invalid_file(self):
        profile = new_profile()
        document = export_profiles({'profiles': [profile], 'active_id': profile['id']})
        for change in ({'format': 'other'}, {'active': 3}, {'profiles': []}):
            bad = dict(document, **change)
            with self.assertRaises(ValueError): import_profiles(bad)


    def test_same_address_different_accounts_are_not_merged(self):
        a, b = new_profile(), new_profile()
        data = normalize_profiles(dict(profiles=[a, b]))
        self.assertEqual(len({c["name"] for c in data["api_connections"]}), 2)
        self.assertEqual([c["key_account"] for c in data["api_connections"]],
                         [a["key_account"], b["key_account"]])
        self.assertEqual(normalize_profiles(data), data)

    def test_provider_names_group_api_versions_but_separate_custom_servers(self):
        from lumileaf.services.profiles import provider_name

        self.assertEqual(provider_name("https://API.DeepSeek.com/v1/"), "DeepSeek 官方")
        self.assertEqual(provider_name("https://api.deepseek.com"), "DeepSeek 官方")
        self.assertEqual(provider_name("https://Gateway.Example.org:443/v1"), "gateway.example.org")
        self.assertEqual(provider_name("https://gateway.example.org/v2"), "gateway.example.org")
        self.assertNotEqual(provider_name("http://localhost:8000/v1"), provider_name("http://localhost:8001"))
        self.assertNotEqual(provider_name("https://api.openai.com.proxy.test"), "OpenAI 官方")

    def test_v1_and_legacy_documents_are_still_readable(self):
        from lumileaf.services.profiles import import_catalog

        for brand in ("paperreader", "lumileaf"):
            data, secrets = import_catalog({
                "format": brand + "-model-profiles", "version": 1, "active": 0,
                "profiles": [{"name": "旧配置", "model": "flash", "endpoint": "https://api.deepseek.com",
                              "api_key": "old-key", "key_account": "api", "context_length": 4096}]})
            account = data["api_connections"][0]["key_account"]
            self.assertNotEqual(account, "api")
            self.assertNotIn("old-key", str(data))
            self.assertEqual(secrets, {account: "old-key"})
            self.assertEqual(active_profile(data)["context_length"], 4096)

    def test_shared_and_unassigned_connections_survive_portable_roundtrip(self):
        from lumileaf.services.profiles import import_catalog, new_connection

        a = dict(new_profile(), model="first")
        b = dict(a, id="two", model="second")
        data = normalize_profiles(dict(profiles=[a, b], active_id="two"))
        extra = new_connection("local", "http://localhost:9000/v1")
        data["api_connections"].append(extra)
        doc = export_profiles(data, {a["key_account"]: "shared-key", extra["key_account"]: "local-key"})
        self.assertEqual(str(doc).count("shared-key"), 1)
        imported, keys = import_catalog(doc)
        self.assertEqual(len(imported["api_connections"]), 2)
        first, second = imported["profiles"]
        self.assertEqual(first["key_account"], second["key_account"])
        self.assertNotEqual(first["key_account"], a["key_account"])
        self.assertEqual(active_profile(imported)["model"], "second")
        self.assertEqual(keys[first["key_account"]], "shared-key")
        self.assertEqual(keys[imported["api_connections"][1]["key_account"]], "local-key")
        self.assertNotIn("shared-key", str(imported))

    def test_invalid_connection_reference_or_endpoint_rejected(self):
        from lumileaf.services.profiles import import_catalog, validate_endpoint

        doc = export_profiles(normalize_profiles(dict(model="test")))
        for invalid in (True, -1, 2, None, "0"):
            doc["profiles"][0]["connection"] = invalid
            with self.assertRaises(ValueError):
                import_catalog(doc)
        for url in ("not a URL", "https://u:key@example.com/v1", "https://example.com?key=secret",
                    "ftp://example.com", "https://example.com:xyz", "https://"):
            with self.assertRaises(ValueError):
                validate_endpoint(url)
