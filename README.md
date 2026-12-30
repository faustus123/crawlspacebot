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
sudo apt install python3-pigpio
sudo apt install python3-pil
sudo apt install git

sudo systemctl enable --now pigpiod
  
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install Adafruit_GPIO Adafruit_SSD1306
~~~

- Checkout the custom software in the home directory of the pi account:

~~~bash
git clone https://github.com/faustus123/crawlspacebot
~~~
  
- Setup the crontab to automatically start the robot control program:

~~~bash
crontab crawlspacebot/crontab.pi
~~~

This should setup a crontab with the following line:
~~~
@reboot ${HOME}/.venv/bin/python3 ${HOME}/crawlspacebot/crawlspacebot.py
~~~

On the mac, make sure the ffmpeg and zmq packages are installed
~~~bash
brew install ffmpeg hidapi
python3 -m venv venv
source venv/bin/activate
pip3 install pyzmq hid
~~~


### Video stream from Raspberry Pi to mac
The `crawlspacebot.py` script that is automatically run by the
crontab above will automatically start the video stream server
with a command similar to this:
~~~
rpicam-vid -t 0 -n --flush=1 --width 640 --height 480 \
  --codec h264 --framerate 15 --bitrate 750000 --intra 15 --inline \
  -o udp://MAC_LAN_IP:7140
~~~

On Mac:
~~~
ffplay -f h264 -framerate 15 -probesize 64 \
  -analyzeduration 0 -flags low_delay -framedrop -sync ext \
  udp://0.0.0.0:7140?fifo_size=500000\&overrun_nonfatal=1
~~~

The robot control connection uses TCP port 7141. Video uses 7140. The
default video profile is intentionally conservative; press Start on the
controller to advance through the higher-resolution profiles if the link
remains stable.

`crawlspacebot_control.py` launches `ffplay` automatically. Slow motor mode
provides 50 percent power; holding the right trigger enables full power.



TROUBLESHOOTING:
--------------------
- I ran into a strange issue where the VNC desktop would start up OK but
  the menus would be short and the terminal windows would be very small.
  Rebooting did not seem to help. Logging out and back in did though. I
  was able to do this through the active VNC session.
