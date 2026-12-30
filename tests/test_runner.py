"""Tests for calibpipe.runner (migrated from test_calibPipeIF.py)."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from calibpipe import runner as calibPipeIF

REFERENCE_FILE = Path(__file__).resolve().parent / "reference" / "calibpipeif_calls.txt"

MOUS = "uid://A001/X1/X1"
PPMR_REL_DIR = "2019.1.01234.S_run1"
SOUS_DIR = "SOUS_uid___A001_X1_Xa"
GOUS_DIR = "GOUS_uid___A001_X1_Xb"
MOUS_DIR = "MOUS_uid___A001_X1_Xc"
PRODUCTS_BASENAME = "uid___A001_X1_Xc"

PPR_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<PipelineProcessingRequest>
  <RelativePath>{PPMR_REL_DIR}/{SOUS_DIR}/{GOUS_DIR}/{MOUS_DIR}</RelativePath>
  <ProjectSummary>
    <ExecBlockId>uid://A002/Xaaa/Xbbb</ExecBlockId>
  </ProjectSummary>
</PipelineProcessingRequest>
"""

PMR_OUTPUT = (
    "Running pipelineMakeRequest...\n"
    f"Project root directory is {PPMR_REL_DIR}\n"
    "no files missing\n"
)


def _write_config(path, root, logdir, run_toml="", paths_toml=""):
    paths_extra = f"\n{paths_toml.strip()}" if paths_toml else ""
    run_block = f"\n[run]\n{run_toml.strip()}\n" if run_toml else ""
    path.write_text(f"""
default_env = "main"

[paths]
scipipe_rootdir = "{root}"
scipipe_logdir  = "{logdir}"{paths_extra}

[envs.main]
casa_root = "/fake/casa/main"
{run_block}""")


def _write_pixi_config(
    path, root, logdir, pixi_dir, pixi_env="default", pixi_bin="/fake/bin/pixi", run_toml=""
):
    run_block = f"\n[run]\n{run_toml.strip()}\n" if run_toml else ""
    path.write_text(f"""
default_env = "modular"

[paths]
scipipe_rootdir = "{root}"
scipipe_logdir  = "{logdir}"
pixi_bin = "{pixi_bin}"

[envs.modular]
pixi_dir = "{pixi_dir}"
pixi_env = "{pixi_env}"
{run_block}""")


def _build_ppmr_tree(root):
    mous_dir = root / PPMR_REL_DIR / SOUS_DIR / GOUS_DIR / MOUS_DIR
    working = mous_dir / "working"
    rawdata = mous_dir / "rawdata"
    products = mous_dir / "products"
    for d in (
        rawdata,
        products,
        working / "pipeline-0" / "html",
        working / "pipeline-1" / "html",
    ):
        d.mkdir(parents=True, exist_ok=True)

    (working / f"PPR_{PRODUCTS_BASENAME}.xml").write_text(PPR_XML)
    (working / "casa_pipescript.py.txt").write_text("print('fixes placeholder')\n")
    (products / f"{PRODUCTS_BASENAME}.casa_pipescript.py").write_text(
        "hifa_importdata(vis=['uid___A001_X1_Xc.ms'])\n"
    )
    (products / f"{PRODUCTS_BASENAME}.casa_piperestorescript.py").write_text(
        "hifa_restoredata(vis=['uid___A001_X1_Xc.ms'])\n"
    )


def _build_flag_dir(flagdir):
    flagdir.mkdir(parents=True, exist_ok=True)
    (flagdir / f"{PRODUCTS_BASENAME}.flagtsystemplate.txt").write_text("# flags\n")
    (flagdir / f"{PRODUCTS_BASENAME}.ms.wvr").mkdir()


def _normalize(text, tmp_root):
    return text.replace(str(tmp_root), "<TMP>")


def _format_calls(calls, tmp_root):
    lines = []
    for entry in calls:
        normalized = [_normalize(str(field), tmp_root) for field in entry]
        lines.append(" | ".join(normalized))
    return "\n".join(lines) + "\n"


def _load_reference():
    text = REFERENCE_FILE.read_text()
    blocks = {}
    name = None
    body = []
    for line in text.splitlines(keepends=True):
        if line.startswith("=====BEGIN "):
            name = line[len("=====BEGIN ") :].split("=====")[0]
            body = []
        elif line.startswith("=====END "):
            blocks[name] = "".join(body)
            name = None
        elif name is not None:
            body.append(line)
    return blocks


class CalibPipeIFCaptureCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.tmp = Path(self._tmpdir.name)

        self.root = self.tmp / "rootdir"
        self.logdir = self.tmp / "logdir"
        self.config = self.tmp / "config.toml"
        self.working = (
            self.root / PPMR_REL_DIR / SOUS_DIR / GOUS_DIR / MOUS_DIR / "working"
        )
        self.rawdata = (
            self.root / PPMR_REL_DIR / SOUS_DIR / GOUS_DIR / MOUS_DIR / "rawdata"
        )
        _write_config(self.config, self.root, self.logdir)
        _build_ppmr_tree(self.root)

    def run_and_capture(self, extra_args, *, run_toml="", paths_toml=""):
        calls = []
        real_getoutput = subprocess.getoutput
        real_copy = shutil.copy
        real_copytree = shutil.copytree

        def fake_getoutput(cmd):
            if cmd.startswith("pipelineMakeRequest"):
                calls.append(("pipelineMakeRequest", cmd))
                return PMR_OUTPUT
            if cmd.startswith("cp "):
                calls.append(("copy", cmd))
            return real_getoutput(cmd)

        def fake_copy(src, dst, *a, **kw):
            calls.append(("copy", "shutil.copy", src, dst))
            return real_copy(src, dst, *a, **kw)

        def fake_copytree(src, dst, *a, **kw):
            calls.append(("copy", "shutil.copytree", src, dst))
            return real_copytree(src, dst, *a, **kw)

        self.casa_cwd = None
        self.casa_environ = None

        def fake_run(cmd):
            if "xvfb-run" in cmd and (
                "/bin/casa " in cmd
                or "/bin/mpicasa " in cmd
                or " casa " in cmd
                or " casampi " in cmd
            ):
                self.casa_cwd = Path(os.getcwd()).resolve()
                self.casa_environ = dict(os.environ)
                calls.append(("casa", cmd))
            return 0

        if run_toml or paths_toml:
            _write_config(
                self.config,
                self.root,
                self.logdir,
                run_toml=run_toml,
                paths_toml=paths_toml,
            )

        argv = (
            [
                f"--mous={MOUS}",
                f"--config={self.config}",
                "--env=main",
            ]
            + extra_args
        )

        with (
            patch.object(calibPipeIF, "getoutput", side_effect=fake_getoutput),
            patch.object(calibPipeIF.shutil, "copy", side_effect=fake_copy),
            patch.object(calibPipeIF.shutil, "copytree", side_effect=fake_copytree),
            patch.object(calibPipeIF.RunLogger, "run", side_effect=fake_run),
            patch.object(calibPipeIF.RunLogger, "runquiet", side_effect=fake_run),
            patch.dict(
                calibPipeIF.os.environ,
                {"CALIBPIPE_NO_SITE_CONFIG": "1"},
                clear=False,
            ),
            redirect_stdout(io.StringIO()),
        ):
            calibPipeIF.main(argv)

        return calls

    def assert_matches_reference(self, name, calls):
        reference = _load_reference()
        self.assertIn(
            name, reference, f"no reference block named {name!r} in {REFERENCE_FILE}"
        )
        actual = _format_calls(calls, self.tmp)
        self.assertEqual(actual, reference[name], f"call sequence mismatch for {name}")


class TestFlagDirCopiesOldProducts(CalibPipeIFCaptureCase):
    def test_flag_dir_reuses_nested_asdms(self):
        flagdir = self.tmp / "flagdir"
        sources = []
        for eb in ("uid___A002_Xaaa_Xbbb", "uid___A002_Xaaa_Xccc"):
            source = flagdir / "previous_run" / "rawdata" / eb
            source.mkdir(parents=True)
            (source / "ASDM.xml").write_text("<ASDM/>")
            sources.append(source)

        calls = self.run_and_capture([], run_toml=f'flag_dir = "{flagdir}"')
        pmr_command = calls[0][1]
        self.assertTrue(pmr_command.endswith(" false false"))
        for source in sources:
            target = self.rawdata / source.name
            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), source.resolve())
            self.assertEqual((source / "ASDM.xml").read_text(), "<ASDM/>")

    def test_flag_dir_yields_pipelineMakeRequest_then_copies_then_casa(self):
        flagdir = self.tmp / "flagdir"
        _build_flag_dir(flagdir)
        calls = self.run_and_capture([], run_toml=f'flag_dir = "{flagdir}"')

        categories = [c[0] for c in calls]
        self.assertEqual(
            categories,
            ["pipelineMakeRequest", "copy", "copy", "copy", "casa"],
            "expected pipelineMakeRequest, then the old-flag-file/wvr copies, then casa",
        )
        self.assert_matches_reference("with_flag_dir", calls)

    def test_flag_dir_keeps_existing_asdm_destination(self):
        flagdir = self.tmp / "flagdir"
        source = flagdir / "uid___A002_Xaaa_Xbbb"
        source.mkdir(parents=True)
        (source / "ASDM.xml").write_text("<ASDM/>")
        target = self.rawdata / source.name
        target.mkdir()
        (target / "ASDM.xml").write_text("<existing/>")

        self.run_and_capture([], run_toml=f'flag_dir = "{flagdir}"')

        self.assertFalse(target.is_symlink())
        self.assertEqual((target / "ASDM.xml").read_text(), "<existing/>")
        self.assertEqual((source / "ASDM.xml").read_text(), "<ASDM/>")

    def test_flag_dir_keeps_existing_asdm_symlink(self):
        flagdir = self.tmp / "flagdir"
        source = flagdir / "uid___A002_Xaaa_Xbbb"
        source.mkdir(parents=True)
        (source / "ASDM.xml").write_text("<ASDM/>")
        target = self.rawdata / source.name
        target.symlink_to(source, target_is_directory=True)

        self.run_and_capture([], run_toml=f'flag_dir = "{flagdir}"')

        self.assertTrue(target.is_symlink())
        self.assertEqual(target.resolve(), source.resolve())


class TestNoFlagDirSkipsCopies(CalibPipeIFCaptureCase):
    def test_no_flag_dir_yields_pipelineMakeRequest_then_casa_with_no_copies(self):
        calls = self.run_and_capture([])

        categories = [c[0] for c in calls]
        self.assertEqual(
            categories,
            ["pipelineMakeRequest", "casa"],
            "with no --flag dir there's nothing old to copy",
        )
        self.assert_matches_reference("without_flag_dir", calls)


class TestCustomRcdir(CalibPipeIFCaptureCase):
    def test_custom_rcdir_creates_startup_and_config(self):
        calls = self.run_and_capture([])
        casa_calls = [c[1] for c in calls if c[0] == "casa"]
        self.assertEqual(len(casa_calls), 1)
        self.assertIn("--cachedir", casa_calls[0])
        self.assertIn("--startupfile", casa_calls[0])
        self.assertIn("--configfile", casa_calls[0])

        startup_file = self.working / ".casa" / "startup.py"
        config_file = self.working / ".casa" / "config.py"
        self.assertTrue(startup_file.is_file())
        self.assertTrue(config_file.is_file())

        startup_content = startup_file.read_text()
        self.assertIn(
            "import pipeline.infrastructure.executeppr as eppr", startup_content
        )
        self.assertIn("pipeline.initcli()", startup_content)

        config_content = config_file.read_text()
        self.assertIn("telemetry_enabled = False", config_content)
        self.assertIn("crashreporter_enabled = False", config_content)

        ipython_file = self.working / ".casa" / "ipython" / "profile_default" / "ipython_config.py"
        self.assertTrue(ipython_file.is_file())
        ipython_content = ipython_file.read_text()
        self.assertIn("c = get_config()", ipython_content)
        self.assertIn("c.HistoryManager.enabled = False", ipython_content)

    def test_no_custom_rcdir_omits_rcdir_args(self):
        calls = self.run_and_capture([], run_toml="use_custom_rcdir = false")
        casa_calls = [c[1] for c in calls if c[0] == "casa"]
        self.assertEqual(len(casa_calls), 1)
        self.assertNotIn("--cachedir", casa_calls[0])
        self.assertNotIn("--rcdir", casa_calls[0])

    def test_get_casa_rcdir_args_legacy_fallback(self):
        legacy_dir = self.tmp / "legacy_casa"
        legacy_dir.mkdir()
        rcdir = self.working / ".casa"
        args = calibPipeIF.get_casa_rcdir_args(legacy_dir, rcdir)
        self.assertEqual(args, ["--rcdir", str(rcdir)])


class TestWorkingDirExecution(CalibPipeIFCaptureCase):
    def test_working_fixes_file_created_and_cwd_switched(self):
        fixes_file = self.working / "sacmPL-fixes.casa.py.txt"
        self.assertFalse(fixes_file.exists())
        orig_cwd = Path(os.getcwd()).resolve()
        self.run_and_capture([])
        self.assertTrue(fixes_file.exists())
        self.assertEqual(self.casa_cwd, self.working.resolve())
        self.assertEqual(Path(os.getcwd()).resolve(), orig_cwd)

    def test_rawdata_fixes_copied_to_working(self):
        rawdata_fixes = self.rawdata / "sacmPL-fixes.casa.py.txt"
        rawdata_fixes.write_text("# custom fix from rawdata\n")
        fixes_file = self.working / "sacmPL-fixes.casa.py.txt"
        self.run_and_capture([])
        self.assertTrue(fixes_file.exists())
        self.assertEqual(fixes_file.read_text(), "# custom fix from rawdata\n")


class TestRunLoggerContextManager(unittest.TestCase):
    def test_run_logger_context_manager_closes_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "test_driver"
            with calibPipeIF.RunLogger(str(log_path)) as l:
                l.log("hello world")
                self.assertFalse(l.fd.closed)
            self.assertTrue(l.fd.closed)

    def test_run_logger_filename_exact_log(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "calibpipe.recipe_reduce.20261016-225521.log"
            with calibPipeIF.RunLogger(str(log_path)) as l:
                l.log("running recipe")
            self.assertTrue(log_path.is_file())
            # Ensure no double-timestamp file was created
            created_files = [p.name for p in Path(tmpdir).iterdir()]
            self.assertEqual(created_files, ["calibpipe.recipe_reduce.20261016-225521.log"])

    def test_run_logger_filename_avoids_duplicate_timestamp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "calibpipe.recipe_reduce.20261016-225521"
            with calibPipeIF.RunLogger(str(log_path)) as l:
                l.log("running recipe")
            expected_file = Path(tmpdir) / "calibpipe.recipe_reduce.20261016-225521.log"
            self.assertTrue(expected_file.is_file())
            created_files = [p.name for p in Path(tmpdir).iterdir()]
            self.assertEqual(created_files, ["calibpipe.recipe_reduce.20261016-225521.log"])

    def test_run_logger_creates_parent_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            nested_log = Path(tmpdir) / "sub1" / "sub2" / "test.log"
            self.assertFalse(nested_log.parent.exists())
            with calibPipeIF.RunLogger(str(nested_log)) as l:
                l.log("nested logger")
            self.assertTrue(nested_log.is_file())

    def test_folded_env_summary_and_subprocess_logging(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "test.log"
            orig_omp = os.environ.get("OMP_NUM_THREADS")
            orig_openblas = os.environ.get("OPENBLAS_NUM_THREADS")
            orig_usersite = os.environ.get("PYTHONNOUSERSITE")
            try:
                os.environ["OMP_NUM_THREADS"] = "4"
                os.environ["OPENBLAS_NUM_THREADS"] = "4"
                os.environ["PYTHONNOUSERSITE"] = "1"
                summary = calibPipeIF.get_folded_env_summary()
                self.assertIn("OMP_NUM_THREADS=4", summary)
                self.assertIn("OPENBLAS_NUM_THREADS=4", summary)
                self.assertIn("PYTHONNOUSERSITE=1", summary)

                logged = []
                calibPipeIF.log_subprocess_environment(
                    logged.append,
                    env={"CASA_ROOT": "/fake/casa", "CUSTOM_VAR": "val123"},
                )
                joined = "\n".join(logged)
                self.assertIn("subprocess runtime environment settings:", joined)
                self.assertIn("OMP_NUM_THREADS = 4", joined)
                self.assertIn("OPENBLAS_NUM_THREADS = 4", joined)
                self.assertIn("CASA_ROOT = /fake/casa", joined)
                self.assertIn("CUSTOM_VAR = val123", joined)

                with calibPipeIF.RunLogger(str(log_path)) as l:
                    l.run("echo hello")
                content = log_path.read_text()
                self.assertIn("subprocess environment: ", content)
                self.assertIn("OMP_NUM_THREADS=4", content)
                self.assertIn("running 'echo hello':", content)
            finally:
                if orig_omp is not None:
                    os.environ["OMP_NUM_THREADS"] = orig_omp
                else:
                    os.environ.pop("OMP_NUM_THREADS", None)
                if orig_openblas is not None:
                    os.environ["OPENBLAS_NUM_THREADS"] = orig_openblas
                else:
                    os.environ.pop("OPENBLAS_NUM_THREADS", None)
                if orig_usersite is not None:
                    os.environ["PYTHONNOUSERSITE"] = orig_usersite
                else:
                    os.environ.pop("PYTHONNOUSERSITE", None)


class TestPixiExecution(CalibPipeIFCaptureCase):
    def setUp(self):
        super().setUp()
        self.pixi_dir = self.tmp / "pixi_ws"
        self.pixi_dir.mkdir()
        (self.pixi_dir / "pyproject.toml").touch()
        self.pixi_config = self.tmp / "pixi_config.toml"
        _write_pixi_config(
            self.pixi_config,
            self.root,
            self.logdir,
            self.pixi_dir,
            pixi_bin="/opt/pixi/bin/pixi",
        )

    def test_pixi_serial_execution(self):
        _write_pixi_config(
            self.pixi_config,
            self.root,
            self.logdir,
            self.pixi_dir,
            pixi_bin="/opt/pixi/bin/pixi",
            run_toml="nprocs = 1",
        )
        calls = self.run_and_capture(
            [
                f"--config={self.pixi_config}",
                "--env=modular",
            ]
        )
        casa_calls = [c[1] for c in calls if c[0] == "casa"]
        self.assertEqual(len(casa_calls), 1)
        cmd = casa_calls[0]
        self.assertIn("/opt/pixi/bin/pixi run --frozen --manifest-path", cmd)
        self.assertIn(f"{self.pixi_dir}/pyproject.toml", cmd)
        self.assertIn(" casa --nocrashreport", cmd)
        self.assertNotIn("casampi", cmd)
        self.assertNotIn("CASA_NPROCS", cmd)
        # Verify custom rcdir casaconfig flags
        self.assertIn("--cachedir", cmd)
        self.assertIn("--configfile", cmd)
        self.assertIn("--startupfile", cmd)
        self.assertIn("--nologger", cmd)
        self.assertIn(f"--logfile {self.working}/casa-", cmd)
        piperun = self.working / "casa_piperun.py"
        self.assertIn(f"-c {piperun.resolve()}", cmd)
        self.assertTrue(piperun.is_file())
        self.assertIn("eppr.executeppr", piperun.read_text())

    def test_pixi_mpi_execution(self):
        _write_pixi_config(
            self.pixi_config,
            self.root,
            self.logdir,
            self.pixi_dir,
            pixi_bin="/opt/pixi/bin/pixi",
            run_toml="nprocs = 16",
        )
        calls = self.run_and_capture(
            [
                f"--config={self.pixi_config}",
                "--env=modular",
            ]
        )
        casa_calls = [c[1] for c in calls if c[0] == "casa"]
        self.assertEqual(len(casa_calls), 1)
        cmd = casa_calls[0]
        self.assertIn("env CASA_NPROCS=16 /opt/pixi/bin/pixi run --frozen --manifest-path", cmd)
        self.assertIn(" casampi --nocrashreport", cmd)
        self.assertIn("--nologger", cmd)
        self.assertIn(f"--logfile {self.working}/casa-", cmd)
        piperun = self.working / "casa_piperun.py"
        self.assertIn(f"-c {piperun.resolve()}", cmd)
        self.assertTrue(piperun.is_file())

    def test_pixi_mpi_execution_with_nprocs_flags(self):
        _write_pixi_config(
            self.pixi_config,
            self.root,
            self.logdir,
            self.pixi_dir,
            pixi_bin="/opt/pixi/bin/pixi",
            run_toml="nprocs = 1\n\n[profiles.mpi16]\nnprocs = 16",
        )
        # Verify -p profile override
        calls = self.run_and_capture(
            [
                f"--config={self.pixi_config}",
                "--env=modular",
                "-p",
                "mpi16",
            ]
        )
        casa_calls = [c[1] for c in calls if c[0] == "casa"]
        self.assertEqual(len(casa_calls), 1)
        self.assertIn("env CASA_NPROCS=16 /opt/pixi/bin/pixi run --frozen --manifest-path", casa_calls[0])

        # Verify --profile override
        calls_long = self.run_and_capture(
            [
                f"--config={self.pixi_config}",
                "--env=modular",
                "--profile=mpi16",
            ]
        )
        casa_calls_long = [c[1] for c in calls_long if c[0] == "casa"]
        self.assertEqual(len(casa_calls_long), 1)
        self.assertIn("env CASA_NPROCS=16 /opt/pixi/bin/pixi run --frozen --manifest-path", casa_calls_long[0])

    def test_pixi_custom_env(self):
        custom_cfg = self.tmp / "custom_pixi.toml"
        _write_pixi_config(
            custom_cfg,
            self.root,
            self.logdir,
            self.pixi_dir,
            pixi_env="casa676-py312",
            pixi_bin="/opt/pixi/bin/pixi",
            run_toml="nprocs = 8",
        )
        calls = self.run_and_capture(
            [
                f"--config={custom_cfg}",
                "--env=modular",
            ]
        )
        casa_calls = [c[1] for c in calls if c[0] == "casa"]
        self.assertEqual(len(casa_calls), 1)
        cmd = casa_calls[0]
        self.assertIn("-e casa676-py312", cmd)
        self.assertIn("casampi", cmd)

    def test_virtual_env_popped_from_environment(self):
        _write_pixi_config(
            self.pixi_config,
            self.root,
            self.logdir,
            self.pixi_dir,
            pixi_bin="/opt/pixi/bin/pixi",
            run_toml="nprocs = 1",
        )
        with patch.dict(os.environ, {"VIRTUAL_ENV": "/tmp/fake_venv"}):
            self.run_and_capture(
                [
                    f"--config={self.pixi_config}",
                    "--env=modular",
                ]
            )
            self.assertIsNotNone(self.casa_environ)
            self.assertNotIn("VIRTUAL_ENV", self.casa_environ)


class TestSymlinkShortcuts(unittest.TestCase):
    """Test convenience symlink generation for project root."""

    def test_create_project_symlinks_relative(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ppmr_dir = root / "2016.2.00105.S_run1"
            working = ppmr_dir / "SOUS_uid___1" / "GOUS_uid___2" / "MOUS_uid___3" / "working"
            working.mkdir(parents=True)
            products = working.parent / "products"
            products.mkdir()
            rawdata = working.parent / "rawdata"
            rawdata.mkdir()

            links = calibPipeIF.create_project_symlinks(ppmr_dir, working)
            self.assertEqual(len(links), 3)

            link_working = ppmr_dir / "working"
            link_products = ppmr_dir / "products"
            link_rawdata = ppmr_dir / "rawdata"

            self.assertTrue(link_working.is_symlink())
            self.assertTrue(link_products.is_symlink())
            self.assertTrue(link_rawdata.is_symlink())

            # Verify target resolution
            self.assertEqual(link_working.resolve(), working.resolve())
            self.assertEqual(link_products.resolve(), products.resolve())
            self.assertEqual(link_rawdata.resolve(), rawdata.resolve())

            # Verify symlinks are relative, not absolute
            target_str = os.readlink(link_working)
            self.assertFalse(os.path.isabs(target_str))
            self.assertEqual(
                target_str,
                os.path.join("SOUS_uid___1", "GOUS_uid___2", "MOUS_uid___3", "working"),
            )

            # Re-running is idempotent and does not error
            links2 = calibPipeIF.create_project_symlinks(ppmr_dir, working)
            self.assertEqual(len(links2), 3)

    def test_create_project_symlinks_flat_noop(self):
        with tempfile.TemporaryDirectory() as td:
            ppmr_dir = Path(td)
            working = ppmr_dir / "working"
            working.mkdir()

            links = calibPipeIF.create_project_symlinks(ppmr_dir, working)
            self.assertEqual(links, [])

    def test_link_weblog_picks_latest_and_relative(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ppmr_dir = root / "2016.2.00105.S_run1"
            working = ppmr_dir / "SOUS_uid___1" / "GOUS_uid___2" / "MOUS_uid___3" / "working"
            working.mkdir(parents=True)

            # Initially no weblog
            self.assertIsNone(calibPipeIF.link_weblog(ppmr_dir, working))

            # First weblog generated
            wl1 = working / "pipeline-20261001T100000" / "html"
            wl1.mkdir(parents=True)
            os.utime(wl1, (1000, 1000))

            link = calibPipeIF.link_weblog(ppmr_dir, working)
            self.assertIsNotNone(link)
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), wl1.resolve())
            target_str = os.readlink(link)
            self.assertFalse(os.path.isabs(target_str))
            self.assertIn("pipeline-20261001T100000", target_str)

            # Second (newer) weblog generated
            wl2 = working / "pipeline-20261001T120000" / "html"
            wl2.mkdir(parents=True)
            os.utime(wl2, (2000, 2000))

            link2 = calibPipeIF.link_weblog(ppmr_dir, working)
            self.assertIsNotNone(link2)
            self.assertEqual(link2.resolve(), wl2.resolve())
            self.assertIn("pipeline-20261001T120000", os.readlink(link2))

    def test_link_weblog_finds_in_products_if_not_in_working(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ppmr_dir = root / "2016.2.00105.S_run1"
            working = ppmr_dir / "SOUS_uid___1" / "GOUS_uid___2" / "MOUS_uid___3" / "working"
            working.mkdir(parents=True)
            products = working.parent / "products"
            wl_prod = products / "pipeline-20261001T150000" / "html"
            wl_prod.mkdir(parents=True)

            link = calibPipeIF.link_weblog(ppmr_dir, working)
            self.assertIsNotNone(link)
            self.assertEqual(link.resolve(), wl_prod.resolve())
            self.assertIn("products", os.readlink(link))

    def test_driver_build_parser_returns_native_run_parser(self):
        p = calibPipeIF.build_parser()
        args = p.parse_args(
            [
                "--mous=uid://A001/X1/X1",
                "--profile=plwg",
                "--env=main",
                "--workdir=/tmp/work",
                "--dry-run",
            ]
        )
        self.assertEqual(args.mous, "uid://A001/X1/X1")
        self.assertEqual(args.profile, "plwg")
        self.assertEqual(args.env, "main")
        self.assertEqual(args.workdir, "/tmp/work")
        self.assertTrue(args.dry_run)

        for retired_flag in ("--symlink-shortcuts", "--log2term", "--staticobscal"):
            with patch("sys.stderr", new=io.StringIO()), self.assertRaises(SystemExit):
                p.parse_args(["--mous=uid://A001/X1/X1", retired_flag])


class TestStaticObscalAndOldcontExecution(CalibPipeIFCaptureCase):
    """Test staticobscal and oldcont staging during MOUS execution."""

    def test_staticobscal_and_oldcont_stage_files_from_obscaldir(self):
        obscal = self.tmp / "obscaldir"
        obscal.mkdir()
        mous_under = "uid___A001_X1_X1"
        (obscal / f"{mous_under}.flux.csv").write_text("static flux\n")
        (obscal / f"{mous_under}.antennapos.csv").write_text("static antpos\n")
        (obscal / f"{mous_under}.cont.dat").write_text("static cont\n")
        (obscal / "uid___A002_Xaaa_Xbbb.flagtemplate.txt").write_text("static eb flag\n")
        (obscal / "uid___A002_Xaaa_Xbbb.antennapos.json").write_text("static eb antpos\n")

        self.run_and_capture(
            [],
            paths_toml=f'obscaldir = "{obscal}"',
            run_toml="staticobscal = true\noldcont = true",
        )

        self.assertEqual((self.working / "flux.csv").read_text(), "static flux\n")
        self.assertEqual(
            (self.working / "antennapos.csv").read_text(), "static antpos\n"
        )
        self.assertEqual((self.working / "cont.dat").read_text(), "static cont\n")
        self.assertEqual(
            (self.working / "uid___A002_Xaaa_Xbbb.flagtemplate.txt").read_text(),
            "static eb flag\n",
        )
        self.assertEqual(
            (self.working / "uid___A002_Xaaa_Xbbb.antennapos.json").read_text(),
            "static eb antpos\n",
        )

    def test_missing_cont_dat_allows_oldcont_and_ancillary_takes_precedence(self):
        obscal = self.tmp / "obscaldir"
        obscal.mkdir()
        mous_under = "uid___A001_X1_X1"
        (obscal / f"{mous_under}.flux.csv").write_text("static flux\n")
        (obscal / f"{mous_under}.cont.dat").write_text("static cont\n")

        anc_flux = self.tmp / "flux.csv"
        anc_flux.write_text("ancillary flux\n")

        self.run_and_capture(
            [],
            paths_toml=f'obscaldir = "{obscal}"',
            run_toml=(
                "staticobscal = true\n"
                "oldcont = true\n"
                f'cont_dat = "{self.tmp / "nonexistent_cont.dat"}"\n'
                f'ancillary = ["{anc_flux}"]'
            ),
        )

        # Explicit ancillary flux.csv must not be overwritten by obscaldir
        self.assertEqual((self.working / "flux.csv").read_text(), "ancillary flux\n")
        # Non-existent cont_dat must allow oldcont fallback from obscaldir
        self.assertEqual((self.working / "cont.dat").read_text(), "static cont\n")


class TestLog2termExecution(CalibPipeIFCaptureCase):
    """Test log2term configuration behavior during execution."""

    def test_log2term_flag_passed_to_casa_call(self):
        calls = self.run_and_capture([], run_toml="log2term = true")
        casa_calls = [c[1] for c in calls if c[0] == "casa"]
        self.assertEqual(len(casa_calls), 1)
        self.assertIn("--log2term", casa_calls[0])

    def test_default_omits_log2term_from_casa_call(self):
        calls = self.run_and_capture([])
        casa_calls = [c[1] for c in calls if c[0] == "casa"]
        self.assertEqual(len(casa_calls), 1)
        self.assertNotIn("--log2term", casa_calls[0])


class TestMousEpprStatements(unittest.TestCase):
    """Test _build_mous_eppr_statements across recipe and useresume variants."""

    def test_image_recipes_use_single_executeppr_call(self):
        for recipe in (
            "image",
            "image_selfcal",
            "image_selfcal_nocube",
            "procedure_hifa_image.xml",
            "procedure_hifa_image_selfcal.xml",
        ):
            stmts = calibPipeIF._build_mous_eppr_statements("PPR.xml", recipe, "info")
            self.assertEqual(
                stmts, ["eppr.executeppr('PPR.xml', importonly=False, loglevel='info')"]
            )

    def test_cal_recipe_uses_one_shot_without_fixes(self):
        for recipe in ("calimage", "procedure_hifa_calimage.xml"):
            stmts = calibPipeIF._build_mous_eppr_statements("PPR.xml", recipe, "debug")
            self.assertEqual(
                stmts, ["eppr.executeppr('PPR.xml', importonly=False, loglevel='debug')"]
            )

    def test_cal_recipe_uses_two_phase_when_fixes_present(self):
        for recipe in ("calimage", "procedure_hifa_calimage.xml"):
            stmts = calibPipeIF._build_mous_eppr_statements(
                "PPR.xml", recipe, "debug", has_fixes=True
            )
            self.assertEqual(
                stmts,
                [
                    "eppr.executeppr('PPR.xml',importonly=True, loglevel='debug')",
                    "execfile('sacmPL-fixes.casa.py.txt')",
                    "eppr.executeppr('PPR.xml',importonly=False,loglevel='debug')",
                ],
            )

    def test_cal_recipe_useresume_uses_breakpoints(self):
        stmts = calibPipeIF._build_mous_eppr_statements(
            "PPR.xml", "calimage", "debug", useresume=True
        )
        self.assertEqual(
            stmts,
            [
                "eppr.executeppr('PPR.xml', breakpoint='hifa_flagdata', bpaction='break', loglevel='debug')",
                "execfile('sacmPL-fixes.casa.py.txt')",
                "eppr.executeppr('PPR.xml', breakpoint='hifa_importdata', bpaction='resume', loglevel='debug')",
            ],
        )


class TestAsdmCacheStaging(unittest.TestCase):
    """Test find_cached_mous_rawdata, stage_cached_asdms, and populate_asdm_cache."""

    def test_populate_and_reuse_asdm_cache(self):
        from calibpipe.steps.staging import (
            extract_proposal_code_from_ppr,
            find_cached_mous_rawdata,
            populate_asdm_cache,
            stage_cached_asdms,
        )

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cache_root = base / "asdm_cache"

            # 1. Initial miss
            self.assertIsNone(find_cached_mous_rawdata(cache_root, "uid://A001/X1590/Xd6b"))

            # 2. Simulate downloaded ASDM + PPR in run1
            run1_raw = base / "run1" / "SOUS_uid___A001_X1590_Xd67" / "GOUS_uid___A001_X1590_Xd68" / "MOUS_uid___A001_X1590_Xd6b" / "rawdata"
            eb_dir = run1_raw / "uid___A002_X1_X2"
            eb_dir.mkdir(parents=True)
            (eb_dir / "ASDM.xml").write_text("<ASDM/>")
            ppr = base / "PPR.xml"
            ppr.write_text("<SciPipeRequest><ProjectSummary><ProposalCode>2021.1.01195.S</ProposalCode></ProjectSummary></SciPipeRequest>")
            self.assertEqual(extract_proposal_code_from_ppr(ppr), "2021.1.01195.S")

            mous_rel = Path("2021.1.01195.S") / "SOUS_uid___A001_X1590_Xd67" / "GOUS_uid___A001_X1590_Xd68" / "MOUS_uid___A001_X1590_Xd6b"
            cached = populate_asdm_cache(cache_root, mous_rel, run1_raw, ["uid://A002/X1/X2"])
            self.assertEqual(len(cached), 1)
            self.assertTrue((cached[0] / "ASDM.xml").is_file())
            self.assertTrue((run1_raw / "uid___A002_X1_X2").is_symlink())

            # 3. Cache hit on run2
            found = find_cached_mous_rawdata(cache_root, "uid://A001/X1590/Xd6b")
            self.assertEqual(found, cache_root / mous_rel / "rawdata")

            run2_raw = base / "run2" / "rawdata"
            staged, missing = stage_cached_asdms(found, run2_raw, ["uid://A002/X1/X2"])
            self.assertEqual(missing, [])
            self.assertEqual(len(staged), 1)
            self.assertTrue(staged[0].is_symlink())
            self.assertEqual(staged[0].resolve(), cached[0].resolve())


if __name__ == "__main__":
    unittest.main()
