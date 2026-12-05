import os
from glob import glob

from setuptools import setup

package_name = 'aisle_guard'

setup(
    name=package_name,
    version='0.1.0',
    packages=[package_name],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        (os.path.join('share', package_name, 'launch'), glob('launch/*.launch.py')),
        (os.path.join('share', package_name, 'config'), glob('config/*.yaml')),
        (os.path.join('share', package_name, 'behavior_trees'), glob('behavior_trees/*.xml')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='Aisle Guard team',
    maintainer_email='team@aisle-guard.invalid',
    description='Aisle Guard patrol node for TurtleBot 4 (LiDAR + depth obstruction check).',
    license='TODO',
    tests_require=['pytest'],
    entry_points={
        'console_scripts': [
            'patrol_node = aisle_guard.patrol_node:main',
        ],
    },
)
