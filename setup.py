from pathlib import Path
import shutil

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildPyWithContracts(build_py):
    """Include the existing conversion contract in built distributions."""

    def run(self):
        super().run()
        destination = Path(self.build_lib) / 'converters' / 'data' / 'conversion_release_contract.json'
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = Path(__file__).parent / 'scripts' / 'conversion_release_contract.json'
        shutil.copyfile(source, destination)

    def get_outputs(self, include_bytecode=True):
        outputs = super().get_outputs(include_bytecode)
        resource = Path(self.build_lib) / 'converters' / 'data' / 'conversion_release_contract.json'
        return [*outputs, str(resource)]


setup(cmdclass={'build_py': BuildPyWithContracts})
