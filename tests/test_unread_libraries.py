"""A library that the code uses and no reader reads is said: after the map, and beside a list it could shorten."""

from __future__ import annotations

import importlib
import json
import os
import pkgutil
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests  # noqa: F401 - settings of its own
from kagkit.adapters import route_map, table_access
from kagkit.adapters.libraries.registry import declared, known
from kagkit.adapters.libraries.scan import ImportScan, imports_of
from scripts import add_source, build, fetch, init, map as draw, query
from tests.test_ddl_kb import commit, git
from tests.test_peers import run

ROOT = Path(__file__).resolve().parents[1]
SERVER = "import Fastify from 'fastify';\nconst app = Fastify();\napp.get('/orders', async () => []);\n"
MANIFEST = json.dumps({"dependencies": {"fastify": "5", "left-pad": "1"}, "devDependencies": {"koa": "2"}}, indent=1)


def reader_modules() -> list[str]:
    found = []
    for package in (route_map, table_access):
        for info in pkgutil.iter_modules(package.__path__):
            module = importlib.import_module(f"{package.__name__}.{info.name}")
            if any(isinstance(item, type) and item.__module__ == module.__name__ and item.__name__.endswith("Reader")
                   and hasattr(item, "read") for item in vars(module).values()):
                found.append(module.__name__)
    return found


class DeclaredTest(unittest.TestCase):
    def test_every_reader_declares_what_it_reads(self) -> None:
        modules = reader_modules()
        self.assertGreater(len(modules), 10)
        for name in modules:
            with self.subTest(name):
                self.assertIsNotNone(getattr(importlib.import_module(name), "READS", None), "add READS to this module, {} when it needs no library")

    def test_what_is_declared_stands_on_the_list(self) -> None:
        for eco, names in declared().items():
            on_list = {name for one in known() if one.eco == eco for name in (*one.imports, *one.packages)}
            self.assertEqual(sorted(names - on_list), [], eco)

    def test_names_of_the_list_are_their_own(self) -> None:
        names = [one.name for one in known()]
        self.assertEqual(len(names), len(set(names)))


class ScanTest(unittest.TestCase):
    def test_imports_of_each_language(self) -> None:
        cases = {
            "a.py": ("from django import urls\nimport celery.schedules\nfrom . import x\n", ["django.urls", "celery.schedules"]),
            "A.java": ("import static org.quartz.JobBuilder.newJob;\nimport okhttp3.*;\nclass A {}\n", ["org.quartz.JobBuilder.newJob", "okhttp3"]),
            "a.php": ("<?php\nuse Slim\\App;\nuse Doctrine\\ORM\\{EntityManager, Mapping};\n",
                      ["Slim\\App", "Doctrine\\ORM\\EntityManager", "Doctrine\\ORM\\Mapping"]),
            "a.ts": ("import k from 'koa';\nconst q = require('bull');\nexport * from 'got';\nimport type { T } from 'ky';\n",
                     ["koa", "bull", "got"]),
            "a.vue": ("<template><p/></template>\n<script setup lang=\"ts\">\nimport x from 'ofetch'\n</script>\n", ["ofetch"]),
        }
        for path, (text, expected) in cases.items():
            with self.subTest(path):
                self.assertEqual(sorted(name for name, _ in imports_of(path, text)[1]), sorted(expected))

    def test_manifests(self) -> None:
        pom = ('<?xml version="1.0" encoding="UTF-8"?>\n<project xmlns="http://maven.apache.org/POM/4.0.0"><dependencies>\n'
               "<dependency><groupId>org.quartz-scheduler</groupId><artifactId>quartz</artifactId></dependency>\n"
               "<dependency><groupId>a</groupId><artifactId>b</artifactId><scope>test</scope></dependency>\n</dependencies></project>\n")
        found = ImportScan().read({
            "pom.xml": pom, "composer.json": '{"require": {"php": ">=8", "slim/slim": "4", "acme/own": "1"}}',
            "pyproject.toml": '[project]\ndependencies = ["Celery[redis]>=5", "rich"]\n',
            "build.gradle": "plugins {}\n", "bad/package.json": "{",
        })
        self.assertEqual({(m.name, m.files, m.path) for m in found.missing},
                         {("Quartz", 0, "pom.xml"), ("Slim", 0, "composer.json"), ("Celery", 0, "pyproject.toml")})
        self.assertEqual(found.unknown, 2)  # acme/own, rich
        self.assertEqual(found.not_read, ("bad/package.json", "build.gradle"))

    def test_an_entity_in_a_pom_is_not_followed(self) -> None:
        found = ImportScan().read({"pom.xml": '<!DOCTYPE p [<!ENTITY x SYSTEM "file:///x">]>\n<project>&x;</project>\n'})
        self.assertEqual(found.not_read, ("pom.xml",))

    def test_a_module_of_the_source_is_no_library(self) -> None:
        found = ImportScan().read({"src/schedule/__init__.py": "", "kombu.py": "", "src/a.py": "from schedule import jobs\nimport kombu\nimport celery\n"})
        self.assertEqual([m.name for m in found.missing], ["Celery"])

    def test_what_a_reader_reads_is_not_missing(self) -> None:
        found = ImportScan().read({"a.ts": "import axios from 'axios';\n", "b.py": "import requests\nfrom django.db import models\n"})
        self.assertEqual(found.missing, ())


class MapTest(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, KAG_CONFIG_DIR=str(self.top / "c"), KAG_CACHE_DIR=str(self.top / "k")))
        self.kb, self.api = self.top / "kb", self.top / "api"
        shutil.copytree(ROOT / "packs/code-repo", self.top / "pack")
        self.run_it(init, "--pack", str(self.top / "pack"))
        self.api.mkdir()
        git(self.api, "init", "-b", "main")
        commit(self.api, {"src/server.ts": SERVER, "package.json": MANIFEST})
        self.run_it(add_source, "api", str(self.api), "--kind", "code", "--branch", "main")
        with (self.kb / "kb.toml").open("a", encoding="utf-8") as config:
            config.write('\n[fallback_ok]\napi = "test"\n')

    def run_it(self, command, *args: str, code: int = 0) -> str:
        done = run(command, *args, "--kb", str(self.kb))
        out = "".join(map(str, done[1:]))
        self.assertEqual(done[0], code, out)
        return out

    def draw(self) -> str:
        self.run_it(fetch)
        out = self.run_it(draw, "--servers", "off")
        self.run_it(build)
        return out

    def test_the_map_says_it_and_a_list_of_routes_says_it(self) -> None:
        line = r"NOTE map api: Fastify \(routes\) .*1 file.*src/server\.ts:1"
        out = self.draw()
        self.assertRegex(out, line)
        self.assertIn("1 other declared librar", out)
        self.assertRegex(self.run_it(draw, "--servers", "off"), line)  # also when nothing was read again
        self.assertRegex(self.run_it(query, "--type", "route"), r"may be short.*Fastify.*api:src/server\.ts:1")
        self.assertIn("library-unread=1", self.run_it(draw, "--status"))
        commit(self.api, {"src/server.ts": "export const x = 1;\n", "package.json": "{}"})
        self.assertNotIn("Fastify", self.draw())
        self.assertNotIn("may be short", self.run_it(query, "--type", "route"))

    def test_a_kind_that_falls_by_more_than_half_is_said_with_the_numbers(self) -> None:
        routes = "".join(f"app.get('/r{n}', (q, r) => r.end());\n" for n in range(4))
        head = "import express from 'express';\nconst app = express();\n"
        commit(self.api, {"src/server.ts": head + routes})
        self.assertNotIn("fell from", self.draw())
        commit(self.api, {"src/server.ts": head + routes.splitlines(keepends=True)[0] * 1})
        self.assertIn("WARN map api: routes fell from 4 to 1", self.draw())
        self.assertNotIn("fell from", self.draw())

    def test_a_pack_without_the_reason_still_takes_the_map(self) -> None:
        types = self.top / "pack" / "types.toml"
        types.write_text(types.read_text(encoding="utf-8").replace('library-unread = "tool"\n', ""), encoding="utf-8")
        out = self.draw()
        self.assertIn("Fastify", out)
        self.assertIn('library-unread = "tool"', out)


if __name__ == "__main__":
    unittest.main()
