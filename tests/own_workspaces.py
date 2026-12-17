"""Workspace checks that ignore every session started by somebody else."""

import os
from pathlib import Path
from unittest import mock

from cycles_studio import adapter


class OwnWorkspaces:
    """Records the worker folders that this process creates during one test.

    Another test run or an open Studio window has its folders in /tmp too, so
    comparing all of them reports sessions that the test does not own.
    """

    def __init__(self, test):
        self.created = []
        create = adapter.tempfile.mkdtemp

        def recording(*args, **options):
            path = create(*args, **options)
            if Path(path).name.startswith(adapter.PREFIX):
                self.created.append(path)
            return path

        patcher = mock.patch.object(adapter.tempfile, "mkdtemp", recording)
        patcher.start()
        test.addCleanup(patcher.stop)

    def left(self):
        return [path for path in self.created if os.path.lexists(path)]
