# 客户端镜像：零构建静态站（原生 ES modules），与后端镜像独立构建、独立发布。
# 资源保持 /static/ 前缀，与后端本地托管（SERVE_CLIENT=true）时的路径一致。
FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html /usr/share/nginx/html/index.html
COPY config.js /usr/share/nginx/html/static/config.js
COPY css /usr/share/nginx/html/static/css
COPY js /usr/share/nginx/html/static/js

EXPOSE 80
