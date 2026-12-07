"""Unit tests for pure helpers in LPM.py.

These tests don't hit the network, npm, or Automation Studio — they exercise
argv munging and package-name normalization in isolation. (Importing `LPM`
does read `src/version.json` at module load time, but that's the only
filesystem touch and it's incidental to the tests themselves.)
"""

import json
import os
import sys

import pytest

import LPM


class TestNormalizePackages:
    def test_empty_input(self):
        packages, versions = LPM._normalize_packages([])
        assert packages == []
        assert versions == []

    def test_none_input(self):
        packages, versions = LPM._normalize_packages(None)
        assert packages == []
        assert versions == []

    def test_single_bare_name(self):
        packages, versions = LPM._normalize_packages(['atn'])
        assert packages == ['@loupeteam/atn']
        assert versions == ['']

    def test_uppercase_is_lowercased(self):
        packages, versions = LPM._normalize_packages(['ATN'])
        assert packages == ['@loupeteam/atn']
        assert versions == ['']

    def test_with_version_suffix(self):
        packages, versions = LPM._normalize_packages(['atn@1.2.3'])
        assert packages == ['@loupeteam/atn']
        assert versions == ['1.2.3']

    def test_multiple_packages_mixed(self):
        packages, versions = LPM._normalize_packages(['atn', 'vartools@0.11.3', 'StringExt'])
        assert packages == ['@loupeteam/atn', '@loupeteam/vartools', '@loupeteam/stringext']
        assert versions == ['', '0.11.3', '']

    def test_version_with_prerelease_tag(self):
        packages, versions = LPM._normalize_packages(['atn@1.2.3-beta.1'])
        assert packages == ['@loupeteam/atn']
        assert versions == ['1.2.3-beta.1']

    def test_returned_lists_are_aligned(self):
        packages, versions = LPM._normalize_packages(['a', 'b@1', 'c@2'])
        assert len(packages) == len(versions) == 3


class TestHoistGlobalFlags:
    def test_empty(self):
        assert LPM._hoist_global_flags([]) == []

    def test_already_in_front(self):
        assert LPM._hoist_global_flags(['--silent', 'install', 'pkg']) == ['--silent', 'install', 'pkg']

    def test_silent_short_after_subcommand(self):
        assert LPM._hoist_global_flags(['install', '-s']) == ['-s', 'install']

    def test_silent_long_after_subcommand(self):
        assert LPM._hoist_global_flags(['install', '--silent']) == ['--silent', 'install']

    def test_silent_after_packages(self):
        assert LPM._hoist_global_flags(['install', 'pkg', '--silent']) == ['--silent', 'install', 'pkg']

    def test_nocolor_short(self):
        assert LPM._hoist_global_flags(['install', 'pkg', '-nc']) == ['-nc', 'install', 'pkg']

    def test_nocolor_long(self):
        assert LPM._hoist_global_flags(['install', 'pkg', '--nocolor']) == ['--nocolor', 'install', 'pkg']

    def test_two_global_flags_after(self):
        result = LPM._hoist_global_flags(['install', 'pkg', '--silent', '--nocolor'])
        # Both flags should land before the subcommand; their relative order is
        # implementation-defined but both must precede 'install'.
        assert result.index('--silent') < result.index('install')
        assert result.index('--nocolor') < result.index('install')
        assert 'pkg' in result and result.index('pkg') > result.index('install')

    def test_unknown_flag_passes_through(self):
        # Subcommand-specific flags like --source must not be hoisted.
        assert LPM._hoist_global_flags(['install', 'pkg', '--source']) == ['install', 'pkg', '--source']

    def test_no_subcommand(self):
        # If no positional ever appears, flags are returned unchanged.
        assert LPM._hoist_global_flags(['--silent']) == ['--silent']


class TestIsKnownCommand:
    @pytest.fixture
    def parser_and_sub(self):
        return LPM._build_parser('LPM')

    @pytest.mark.parametrize(
        'cmd',
        ['install', 'uninstall', 'login', 'logout', 'status', 'init', 'view', 'info', 'list'],
    )
    def test_known_subcommands(self, parser_and_sub, cmd):
        parser, sub = parser_and_sub
        assert LPM._is_known_command(parser, sub, [cmd]) is True

    def test_unknown_command_returns_false(self, parser_and_sub):
        parser, sub = parser_and_sub
        assert LPM._is_known_command(parser, sub, ['ci']) is False

    def test_help_short(self, parser_and_sub):
        parser, sub = parser_and_sub
        assert LPM._is_known_command(parser, sub, ['-h']) is True

    def test_help_long(self, parser_and_sub):
        parser, sub = parser_and_sub
        assert LPM._is_known_command(parser, sub, ['--help']) is True

    def test_version(self, parser_and_sub):
        parser, sub = parser_and_sub
        assert LPM._is_known_command(parser, sub, ['-v']) is True

    def test_global_flag_then_known_command(self, parser_and_sub):
        parser, sub = parser_and_sub
        assert LPM._is_known_command(parser, sub, ['--silent', 'install']) is True

    def test_global_flag_then_unknown_command(self, parser_and_sub):
        parser, sub = parser_and_sub
        assert LPM._is_known_command(parser, sub, ['--silent', 'ci']) is False

    def test_empty_argv(self, parser_and_sub):
        parser, sub = parser_and_sub
        assert LPM._is_known_command(parser, sub, []) is False


def _writeLibrary(directory, dependencies, manifest=None):
    directory.mkdir(parents=True, exist_ok=True)
    entries = '\n'.join(f'    <Dependency ObjectName="{name}" />' for name in dependencies)
    (directory / 'Binary.lby').write_text(
        "<?xml version='1.0' encoding='utf-8'?>\n"
        '<Library xmlns="http://br-automation.co.at/AS/Library" Version="1.0.0" SubType="Binary">\n'
        f'  <Files />\n  <Dependencies>\n{entries}\n  </Dependencies>\n</Library>\n'
    )
    if manifest is not None:
        (directory / 'package.json').write_text(json.dumps(manifest))


class TestInstallAnnouncesAsDependencies:
    """`lpm install` names the B&R libraries the installed packages need (issue #10).

    npm and authentication are stubbed; node_modules is laid out the way npm
    leaves it after installing vartools and its stringext dependency.
    """

    MESSAGE = 'Automation Studio libraries, which LPM does not install'

    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        (tmp_path / 'package.json').write_text(json.dumps({'name': 'demo', 'dependencies': {}}))
        modules = tmp_path / 'node_modules' / '@loupeteam'
        _writeLibrary(
            modules / 'vartools',
            ['sys_lib', 'AsBrStr', 'AsBrWStr', 'stringext'],
            {'name': '@loupeteam/vartools', 'lpm': {'type': 'library'}, 'dependencies': {'@loupeteam/stringext': '*'}},
        )
        _writeLibrary(
            modules / 'stringext',
            ['astime', 'AsBrStr', 'AsBrWStr'],
            {'name': '@loupeteam/stringext', 'lpm': {'type': 'library'}, 'dependencies': {}},
        )
        _writeLibrary(tmp_path / 'Logical' / 'Libraries' / '_AS' / 'AsBrStr', [])
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(LPM, 'isAuthenticated', lambda: True)
        monkeypatch.setattr(LPM, 'installPackages', lambda packages, versions: None)
        return tmp_path

    @staticmethod
    def _run(monkeypatch, *args):
        monkeypatch.setattr(sys, 'argv', ['lpm.py', '--nocolor', 'install', *args])
        LPM.main()

    def test_lists_as_libraries_missing_from_the_project(self, project, monkeypatch, capsys):
        self._run(monkeypatch, 'vartools')
        out = capsys.readouterr().out
        assert self.MESSAGE in out
        assert '  AsBrWStr, astime, sys_lib\n' in out

    def test_install_without_arguments_uses_package_json(self, project, monkeypatch, capsys):
        (project / 'package.json').write_text(json.dumps({'dependencies': {'@loupeteam/vartools': '*'}}))
        self._run(monkeypatch)
        assert '  AsBrWStr, astime, sys_lib\n' in capsys.readouterr().out

    def test_silent_when_project_already_has_them(self, project, monkeypatch, capsys):
        for name in ('astime', 'AsBrWStr', 'sys_lib'):
            _writeLibrary(project / 'Logical' / 'Libraries' / '_AS' / name, [])
        self._run(monkeypatch, 'vartools')
        out = capsys.readouterr().out
        assert 'Operation completed successfully.' in out
        assert self.MESSAGE not in out

    def test_failed_npm_install_does_not_announce(self, project, monkeypatch, capsys):
        def failingInstall(packages, versions):
            raise RuntimeError('npm failed')

        monkeypatch.setattr(LPM, 'installPackages', failingInstall)
        self._run(monkeypatch, 'vartools')
        assert self.MESSAGE not in capsys.readouterr().out

    def test_source_install_reads_the_cloned_source(self, project, monkeypatch, capsys):
        sourcePath = os.path.join('.', 'TempObjects', 'atn', 'src', 'Atn')
        _writeLibrary(
            project / sourcePath,
            ['AsIOTime', 'vartools'],
            {'name': '@loupeteam/atn', 'lpm': {'type': 'library'}, 'dependencies': {'@loupeteam/vartools': '*'}},
        )

        def fakeInstallSource(package, version, sourceDependencies):
            sourceDependencies += ['@loupeteam/vartools', '@loupeteam/stringext']
            sourceInfo = {package: {'repoPath': '', 'packageSourcePath': sourcePath, 'logicalPath': ''}}
            (project / 'TempObjects' / 'sourceInfo.json').write_text(json.dumps(sourceInfo))

        monkeypatch.setattr(LPM, 'installSource', fakeInstallSource)
        self._run(monkeypatch, '--source', 'atn')
        assert '  AsBrWStr, AsIOTime, astime, sys_lib\n' in capsys.readouterr().out

    def test_source_install_without_packages_does_not_crash(self, project, monkeypatch, capsys):
        # No TempObjects folder exists yet, so sourceInfo.json cannot be created.
        self._run(monkeypatch, '--source')
        out = capsys.readouterr().out
        assert 'Operation completed successfully.' in out
        assert self.MESSAGE not in out
        assert not (project / 'TempObjects').exists()

    def test_malformed_manifest_does_not_fail_the_install(self, project, monkeypatch, capsys):
        (project / 'node_modules' / '@loupeteam' / 'stringext' / 'package.json').write_text('{not json')
        monkeypatch.setattr(LPM, 'syncPackages', lambda packages: None)
        monkeypatch.setattr(LPM, 'getAllDependencies', lambda packages: ['@loupeteam/vartools', '@loupeteam/stringext'])
        self._run(monkeypatch, 'vartools')
        out = capsys.readouterr().out
        assert 'Operation completed successfully.' in out
        assert 'Could not check' in out
