"""Synthetic Linux inventory shared by offline suite validation."""

def inventory():
    # typec has no driver on the product: the MCU firmware does not expose UCSI (flipperone-project#83).
    bound = ('haptic', 'input', 'leds')
    i2c = [{'name': address, 'compatible': [name], 'driver': driver} for address, name, driver in
           [('6-001a', 'nuvoton,nau8822', 'nau8822'), ('0-0069', 'flipper,one-mcu', 'flipper-one-mcu'),
            ('1-0023', 'rockchip,rk806', 'rk8xx-i2c'), ('2-006b', 'ti,bq25798', 'bq257xx'),
            ('2-0055', 'ti,bq28z620', 'bq27xxx-battery'), ('2-0020', 'nxp,pcal6416', 'pca953x'),
            ('2-0040', 'ti,ina4230', 'ina4230'), ('2-0041', 'ti,ina4230', 'ina4230'),
            ('2-0043', 'ti,ina4230', 'ina4230'), ('2-0044', 'ti,ina4230', 'ina4230'),
            ('2-0046', 'ti,ina4230', 'ina4230'), ('2-0045', 'ti,ina219', 'ina2xx')]]
    inputs = [{'name': name, 'driver': driver, 'events': ['event0']} for name, driver in
       [('Flipper One Buttons','flipper-one-input'), ('Flipper One Touchpad','flipper-one-input'),
        ('Flipper One Headset','flipper-one-input'), ('Flipper One Software Buttons','flipper-one-input'),
        ('Flipper One Haptic','flipper-one-haptic'), ('rk805 pwrkey','rk805-pwrkey')]]
    return {'model': 'Flipper One rev. F0B1C2', 'i2c': i2c, 'sound': [{'id': name, 'driver': 'asoc-simple-card', 'control': True,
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
               for name in ('link','wifi','eth0','eth1')]
              + [{'name':'yellow:'+name,'driver':'leds-gpio','colors':[]} for name in ('heartbeat','status')],
       'rtc':[{'driver':'rtc-hym8563','devnode':'/dev/rtc0','date':'2026-10-15',
               'since_epoch':1792000000,'system_epoch':1792000001}],
       'ufs':[{'controller':{'driver':'ufshcd'},'state':'running','size':'123','devnode':'/dev/sda'}],
       'ufs_health':{'manufacturer':'BIWIN','product':'BWU2A0526B128G','pre_eol_info':'0x01',
                     'life_time_estimation_a':'0x01','life_time_estimation_b':'0x01',
                     'raw_device_capacity':'0x000000000EE64000'},
       'mcu_functions':[{'name':'flipper-one-'+name,'driver':'flipper-one-'+name if name in bound else None}
                        for name in ('haptic','input','leds','power','regulators','thermal','typec')],
       'usb':[{'name':'1-1','usb_id':'3431:6241','driver':'onboard-usb-dev','speed':'480'},
              {'name':'2-1','usb_id':'3431:6341','driver':'onboard-usb-dev','speed':'5000'},
              {'name':'2-1.1','usb_id':'0e8d:7961','driver':'usb','speed':'5000'}],
       'typec':[{'name':'port0','compatible':['fcs,fusb302'],'driver':'typec_fusb302'},
                {'name':'port1','compatible':['ti,hd3ss3220'],'driver':'hd3ss3220'}],
       'power_supply':[{'name':'bq28z620-0','type':'Battery','driver':'bq27xxx-battery','present':'1',
                        'health':'Good','voltage_now':'8587000','temp':'275','capacity':'96'},
                       {'name':'bq257xx-charger','type':'USB','driver':'bq257xx-charger'},
                       {'name':'tcpm-source-psy-2-0022','type':'USB','driver':'typec_fusb302'}],
       'system_state':{'returncode':0,'stdout':'running'},
       'usb_gadgets':[{'vendor':'0x37c1','product':'0xf12f','udc':'synthetic-controller','serials':['synthetic-dut']}],
       'cpu_online':'0-7', 'cpu':[{'name':f'cpu{index}','online':True} for index in range(8)],
       'cpufreq':[{'name':'policy0','cpus':'0 1 2 3','driver':'cpufreq-dt','max_khz':2016000},
                  {'name':'policy4','cpus':'4 5 6 7','driver':'cpufreq-dt','max_khz':2208000}],
       'meminfo':{'MemTotal':'8129060 kB', 'MemAvailable':'4000000 kB'},
       'thermal':[{'type':zone,'temp':40000} for zone in ('package-thermal','bigcore-thermal','littlecore-thermal',
                  'gpu-thermal','npu-thermal','ddr-thermal','bq28z620-0')]}
