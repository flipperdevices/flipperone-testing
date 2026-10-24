"""Synthetic Linux inventory shared by offline suite validation."""

def inventory():
    i2c = [{'compatible': [name], 'driver': driver} for name, driver in
           [('nuvoton,nau8822', 'nau8822'), ('flipper,one-mcu', 'flipper-one-mcu')]]
    inputs = [{'name': name, 'driver': driver, 'events': ['event0']} for name, driver in
       [('Flipper One Buttons','flipper-one-input'), ('Flipper One Touchpad','flipper-one-input'),
        ('Flipper One Headset','flipper-one-input'), ('Flipper One Software Buttons','flipper-one-input'),
        ('Flipper One Haptic','flipper-one-haptic')]]
    return {'i2c': i2c, 'sound': [{'id': name, 'driver': 'asoc-simple-card', 'control': True,
           'playback': True, 'capture': True} for name in ('NAU8822','HDMI','DP0')],
       'ethernet_aliases': {'ethernet0': '/eth0', 'ethernet1': '/eth1'},
       'net': [{'of_path': '/eth0','driver':'rk_gmac-dwmac','phy_driver':'fake'},
               {'of_path': '/eth1','driver':'rk_gmac-dwmac','phy_driver':'fake'},
               {'driver':'mt7921u','phy80211':'phy0'}],
       'wifi':[{'driver':'mt7921u','usb_id':'0e8d:7961','phy':'phy0'}],
       'bluetooth':[{'driver':'btusb','usb_id':'0e8d:7961'}],
       'drm':[{'name':'card0','driver':'flipper_one_display','devnode':'/dev/dri/card0',
               'connectors':[{'status':'connected','modes':['256x144']}]},
              {'name':'renderD128','driver':'panfrost','devnode':'/dev/dri/renderD128'}],
       'input':inputs,
       'leds':[{'name':'flipper-one:rgb:'+name,'driver':'flipper-one-leds','colors':['red','green','blue']}
               for name in ('link','wifi','eth0','eth1')],
       'rtc':[{'driver':'rtc-hym8563','devnode':'/dev/rtc0','date':'2026-10-15'}],
       'ufs':[{'controller':{'driver':'ufshcd'},'state':'running','size':'123','devnode':'/dev/sda'}]}
