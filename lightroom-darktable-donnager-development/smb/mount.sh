#!/usr/bin/env bash
sudo mkdir -p /mnt/photos
sudo mount -t cifs -o file_mode=0664,dir_mode=0775,username=chris,password=${SMBPASSWORD},uid=1000,gid=1000 //nas.thebutlers.me/photos /mnt/photos
