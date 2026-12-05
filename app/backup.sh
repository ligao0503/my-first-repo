#!/bin/bash
cd "$(dirname "$0")"
mkdir -p data/backups
filename="mes_$(date +%Y%m%d_%H%M%S).db"
cp data/mes.db "data/backups/$filename"
echo "backup created: data/backups/$filename"
