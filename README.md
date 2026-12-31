# crawlspacebot
Code for small robot built to examine my crawlspace

## Installation/setup

### microSD card and raspberry Pi inital setup

Use Raspberry Pi Imager program with a new microSD card. This robot uses a Raspberry Pi 2 Model B (others should also work). Select the following when building the image:

Raspberry Pi OS (other)
Raspberry Pi OS Lite (32-bit)

Insert microSD (if not already) and select it.

<pre>
Enter hostname
Enter National Capital, timezone, etc.
Enter username/password
Enter SSID and SSID password
Enable ssh and keep "Use password authentication"
You do not need to enable Raspberry Pi Connect
</pre>

This will save  you from having to connect to the external monitor, keyboard, mouse to get the pi on the network and accessible via ssh.

Once the microSD is written, put it in the RPi and
boot it up.

You will either need to look at the WiFi router to find the IP address of the RPi or plug in an HDMI cable and wait for it to show on the screen. Note that on boot it can take a few minutes before the sshd server is up and accepting connections. If watching via HDMI, you'll see the login prompt come up and it may be another full minute before the ssh server starts. (It prints a message.)

Once you are able to log in via ssh. Run:

  "sudo raspi-config"

  Apply the following settings:

~~~bash
Interface Options -> I2C -> enabled
Interface Options -> Serial -> disable login shell over serial
Interface Options -> Serial -> enable serial port hardware
~~~

  NOTE: You must reboot after changing the settings since the /dev/ttyS0
        device won't be there until the serial option was enabled.


- Install various software pieces.

~~~bash
sudo apt install python3-zmq
sudo apt install python3-gpiozero python3-lgpio
sudo apt install python3-pil
sudo apt install python3-luma.oled
sudo apt install git
  
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
~~~

On Raspberry Pi 5, do not install or start `pigpiod`. The pigpio daemon does
not support the Pi 5 RP1 GPIO interface. This project uses gpiozero with the
lgpio backend for motor PWM and digital outputs.

- Checkout the custom software in the home directory of the pi account:

~~~bash
git clone https://github.com/faustus123/crawlspacebot
~~~
  
- Setup the crontab to automatically start the robot control program:

~~~bash
crontab crawlspacebot/crontab.pi
~~~

Run manually with `python3 crawlspacebot.py -v` to print telemetry every
2 seconds. Repeat `-v` (`-vv`) for higher verbosity; the default is level 1.
Press Ctrl-C to stop the robot controller and motors cleanly.
Automatic Wi-Fi reassociation is disabled unless `--reassociate` is added.

Use `python3 crawlspacebot.py --no-robot-hardware --no-video -v` for a
telemetry-only test with no servos, motors, laser, headlight, or I2C display.

Use `python3 crawlspacebot.py --no-video` on the robot to run controls and
telemetry without starting `rpicam-vid`. Use
`python3 crawlspacebot_control.py 192.168.1.2 --no-video` on the desktop to
print telemetry and control RTT in the terminal without connecting to the
video stream.

This should setup a crontab with the following line:
~~~
@reboot ${HOME}/.venv/bin/python3 ${HOME}/crawlspacebot/crawlspacebot.py
~~~

On the mac, make sure the ffmpeg and zmq packages are installed
~~~bash
brew install hidapi
python3 -m venv venv
source venv/bin/activate
pip3 install pyzmq hid opencv-python numpy
~~~


### Video stream from Raspberry Pi to mac
The `crawlspacebot.py` script that is automatically run by the
crontab above will automatically start the video stream server
with a command similar to this:
~~~
rpicam-vid -t 0 -n --listen --mode 2592:1944 \
  --width 1296 --height 972 --codec h264 --flush --framerate 10 \
  -o tcp://0.0.0.0:7140
~~~

On Mac, `crawlspacebot_control.py` opens an embedded OpenCV window and
displays received FPS, control round-trip latency, Pi CPU/RAM, network
I/O, Wi-Fi RSSI, gateway reachability, reassociation attempts, and target
FPS over the video. Press `q` or Ctrl-C to exit.

The robot control connection uses TCP port 7141. Video uses 7140.
The active video configuration is temporarily restored to the original
1296x972 H.264/TCP profile for performance comparison.

`crawlspacebot_control.py` opens an embedded OpenCV video window. It also
shows 2-second Pi telemetry and control round-trip latency. Slow motor mode
provides 50 percent power; holding the right trigger enables full power.



TROUBLESHOOTING:
--------------------
- I ran into a strange issue where the VNC desktop would start up OK but
  the menus would be short and the terminal windows would be very small.
  Rebooting did not seem to help. Logging out and back in did though. I
  was able to do this through the active VNC session.
