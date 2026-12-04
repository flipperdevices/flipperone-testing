# Import this file as a RouterOS administrator.
:do {
    :if ([:len [/system/script/find where name="fo-wifi-lease-watchdog"]]>0 || [:len [/tool/netwatch/find where name="fo-wifi-lease-watchdog"]]>0) do={
        :error "Wi-Fi watchdog already installed"
    }
    /system/script/add name="fo-wifi-lease-watchdog" policy=read,write,test source={
        # Process REST requests and expired leases in the same RouterOS job.
        :if ([/system/script/job/print count-only where script=[:jobname]]>1) do={:return}
        :local timer [/tool/netwatch/find where name="fo-wifi-lease-watchdog"]
        :local leases [:deserialize from=json value=[/tool/netwatch/get $timer comment] options=json.no-string-conversion]
        :local menuFields {
            "/interface/wifi"="name,master-interface,configuration.mode,configuration.ssid,configuration.hide-ssid,configuration.station-roaming,mac-address,disabled,datapath.bridge,datapath.client-isolation,security.ft,security.ft-over-ds,security.authentication-types,security.management-protection,security.passphrase,security.encryption,security.wps";
            "/ip/dhcp-client"="interface,add-default-route,use-peer-dns,use-peer-ntp,disabled";
            "/ip/firewall/filter"="place-before,chain,action,in-interface,out-interface,connection-state,protocol,src-address,dst-address,src-port,dst-port";
            "/ipv6/firewall/filter"="place-before,chain,action,in-interface,out-interface";
            "/ip/vrf"="name,interfaces,place-before"
        }
        :local cleanupOrder {"/ip/dhcp-client";"/ip/firewall/filter";"/ipv6/firewall/filter";"/ip/vrf";"/interface/wifi"}
        :local ownerPrefix "lab-wifi/lease/"
        :local save do={
            /tool/netwatch/set $timer comment=[:serialize to=json value=$leases options=json.no-string-conversion]
        }
        :local active do={
            :local now [:tonum [:timestamp]]
            :local up [:tonum [/system/resource/get uptime]]
            :local boot ($now - $up)
            :return ([:typeof $lease]="array" && ($lease->"expires")>$now && ($lease->"until")>$up && ($lease->"boot")>=($boot - 5) && ($lease->"boot")<=($boot + 5))
        }
        :local cleanup do={
            :local tagPattern ("^" . $owner . "[0-9a-f]{32}\$")
            /interface/wifi/disable [/interface/wifi/find where master=no and comment~$tagPattern]
            :foreach menu in=$cleanupOrder do={
                :local remove [:parse ($menu . "/remove [" . $menu . "/find where comment~\$tagPattern]")]
                $remove tagPattern=$tagPattern
            }
        }
        :foreach token,lease in=$leases do={
            :if (![$active lease=$lease]) do={
                :onerror problem in={
                    $cleanup owner=($ownerPrefix . $token . "/") cleanupOrder=$cleanupOrder
                    :set ($leases->$token)
                    $save leases=$leases timer=$timer
                } do={:log warning "fo-wifi lease cleanup will retry"}
            }
        }
        :foreach message in=[/system/script/find where name~"^fo-wifi-request-"] do={
            :local status [/system/script/get $message comment]
            :local now [:tonum [:timestamp]]
            :if ($status~"^pending/") do={
                :local reply {ok=false;error="invalid Wi-Fi lease request"}
                :onerror problem in={
                    :local query [:deserialize from=json value=[/system/script/get $message source] options=json.no-string-conversion]
                    :local op ($query->"operation")
                    :local token ($query->"lease")
                    :if ([:typeof $token]!="str" || !($token~"^[0-9a-f]{32}\$")) do={:error "invalid lease id"}
                    :local owner ($ownerPrefix . $token . "/")
                    :local lease ($leases->$token)
                    :local live [$active lease=$lease]
                    :if ($op="acquire" || $op="renew") do={
                        :if (($op="renew" && !$live) || ($op="acquire" && [:typeof $lease]="array")) do={
                            :set ($reply->"error") "lease unavailable"
                            :error "lease unavailable"
                        }
                        :local ttl ($query->"ttl")
                        :if ([:typeof $ttl]!="num" || $ttl<10 || $ttl>300) do={:error "invalid lease length"}
                        :local up [:tonum [/system/resource/get uptime]]
                        :if ($op="acquire") do={:set lease [:toarray ""]}
                        :set ($lease->"expires") ($now+$ttl)
                        :set ($lease->"until") ($up+$ttl)
                        :set ($lease->"boot") ($now-$up)
                        :set ($leases->$token) $lease
                        :set ($reply->"error") "could not save lease"
                        $save leases=$leases timer=$timer
                        :set reply {ok=true;expires=($now+$ttl)}
                    } else={
                        :if ($op="release") do={
                            :if ([:typeof $lease]="array") do={
                                :set ($lease->"expires") 0
                                :set ($leases->$token) $lease
                                :set ($reply->"error") "could not mark lease for release"
                                $save leases=$leases timer=$timer
                                :set ($reply->"error") "could not clean up lease resources"
                                $cleanup owner=$owner cleanupOrder=$cleanupOrder
                                :set ($leases->$token)
                                :set ($reply->"error") "could not remove lease"
                                $save leases=$leases timer=$timer
                            }
                            :set reply {ok=true}
                        } else={
                            :if (!$live) do={
                                :set ($reply->"error") "lease unavailable"
                                :error "lease unavailable"
                            }
                            :local menu ($query->"menu")
                            :local allowed ($menuFields->$menu)
                            :if ([:typeof $allowed]!="str") do={:error "unknown resource type"}
                            :if ($op!="create" && $op!="remove-owned" && $op!="update" && $op!="delete") do={:error "unknown operation"}
                            :local fields ($query->"fields")
                            :local args ""
                            :foreach key,value in=$fields do={
                                :if (!($key~"^[a-z0-9.-]+\$") || [:typeof [:find ("," . $allowed . ",") ("," . $key . ",")]]="nil") do={:error "unknown resource field"}
                                :set args ($args . " " . $key . "=(\$fields->\"" . $key . "\")")
                            }
                            :if ($op="create" || $op="remove-owned") do={
                                :local resource ($query->"resource")
                                :if ([:typeof $resource]!="str" || !($resource~"^[0-9a-f]{32}\$")) do={:error "invalid resource id"}
                                :local tag ($owner . $resource)
                                :local removed ($lease->"removed")
                                :if ($op="create") do={
                                    :if ([:typeof $removed]="array" && ($removed->$resource)=true) do={
                                        :set ($reply->"error") "resource creation was cancelled"
                                        :error "resource creation was cancelled"
                                    }
                                    :set ($reply->"error") "could not create resource"
                                    :local create [:parse (":return [" . $menu . "/add comment=\$tag" . $args . "]")]
                                    :local id [$create fields=$fields tag=$tag]
                                    :set reply {ok=true;id=[:tostr $id]}
                                } else={
                                    # Remember cleanup through renewals in case the create has yet to arrive.
                                    :if ([:typeof $removed]!="array") do={:set removed [:toarray ""]}
                                    :set ($removed->$resource) true
                                    :set ($lease->"removed") $removed
                                    :set ($leases->$token) $lease
                                    :set ($reply->"error") "could not save resource cancellation"
                                    $save leases=$leases timer=$timer
                                    :set ($reply->"error") "could not remove owned resource"
                                    :local remove [:parse ($menu . "/remove [" . $menu . "/find where comment=\$tag]")]
                                    $remove tag=$tag
                                    :set reply {ok=true}
                                }
                            } else={
                                :local id [:toid ($query->"id")]
                                :set ($reply->"error") "could not check resource ownership"
                                :local getTag [:parse (":if ([:len [" . $menu . "/find where .id=\$id]]=0) do={:return \"\"}; :return [" . $menu . "/get \$id comment]")]
                                :local tag [$getTag id=$id]
                                :if ($op="delete" && $tag="") do={
                                    :set reply {ok=true}
                                } else={
                                    :if (!($tag~("^" . $owner . "[0-9a-f]{32}\$"))) do={
                                        :set ($reply->"error") "resource belongs to another lease"
                                        :error "resource belongs to another lease"
                                    }
                                    :if ($op="update") do={
                                        :set ($reply->"error") "could not update resource"
                                        :local change [:parse ($menu . "/set \$id" . $args)]
                                        $change id=$id fields=$fields
                                    } else={
                                        :set ($reply->"error") "could not delete resource"
                                        :local remove [:parse ($menu . "/remove \$id")]
                                        $remove id=$id
                                    }
                                    :set reply {ok=true}
                                }
                            }
                        }
                    }
                } do={}
                /system/script/set $message source=":return" comment=("done/" . $now . "/" . [:serialize to=json value=$reply options=json.no-string-conversion])
            } else={
                :local end [:find $status "/" 5]
                :if ($status~"^done/" && [:tonum [:pick $status 5 $end]]<($now - 60)) do={/system/script/remove $message}
            }
        }
    }
    :onerror err in={
        /tool/netwatch/add name="fo-wifi-lease-watchdog" host=127.0.0.1 type=simple interval=1s timeout=500ms start-delay=1s startup-delay=1s comment="{}" test-script="/system/script/run fo-wifi-lease-watchdog use-script-permissions"
    } do={
        /system/script/remove [find where name="fo-wifi-lease-watchdog"]
        :error $err
    }
}
