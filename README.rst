Mission Control
===============

Watch Heron, BlueBoat or Surveyor on a map, record sensor data and control
the boat from Python. You can try the desktop app without connecting a boat.

Install and run the demo
------------------------

Install Git, `uv <https://docs.astral.sh/uv/getting-started/installation/>`_
and `Rust via rustup <https://rustup.rs/>`_. You'll also need a C/C++
compiler and linker. On macOS, run ``xcode-select --install`` if you don't
already have the command line tools.

Open a terminal and run these commands on your computer.

.. code-block:: sh

   git clone https://github.com/FIU-MoRA-Lab/mission-control.git
   cd mission-control
   uv sync
   uv run mission-control --boat heron --demo

The project selects Python 3.13 and the required Rust toolchain. The first
launch builds the desktop app, which can take a few minutes. When the map
opens, you're ready to explore the simulated boat.

For later launches, run the last command from the ``mission-control`` folder.
See the `installation guide <https://fiu-mora-lab.github.io/mission-control/start/installation/>`_
or `troubleshooting <https://fiu-mora-lab.github.io/mission-control/reference/troubleshooting/>`_
if the window doesn't open.

Connect a boat
--------------

* `Direct <https://fiu-mora-lab.github.io/mission-control/start/direct/>`_
  connects your computer to the boat and saves recordings on your computer.
* `ROS over Zenoh <https://fiu-mora-lab.github.io/mission-control/start/ros/>`_
  runs services onboard so the boat can keep recording if the radio drops.
  The guide covers installing and updating the containers from shore.

Follow the setup guide for
`Heron and BlueBoat <https://fiu-mora-lab.github.io/mission-control/boats/bluerobotics/>`_
or `Surveyor <https://fiu-mora-lab.github.io/mission-control/boats/surveyor/>`_.

Use Python
----------

Start by `recording five seconds of GPS <https://fiu-mora-lab.github.io/mission-control/sdk/overview/>`_
while the boat is stationary. The same script works across boats and
connections. Change ``--boat`` and ``--transport`` when you run it.

* `Control and motion <https://fiu-mora-lab.github.io/mission-control/sdk/motion/>`_
* `Follow waypoints <https://fiu-mora-lab.github.io/mission-control/sdk/routes/>`_
* `Python API reference <https://fiu-mora-lab.github.io/mission-control/reference/sdk/>`_
* `Full documentation <https://fiu-mora-lab.github.io/mission-control/>`_
