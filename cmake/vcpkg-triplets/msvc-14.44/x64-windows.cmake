# Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.
#
# x64-windows with dependencies built by MSVC 14.44 (v143).
# MSVC 14.52 (VS 2026 default) miscompiles boost::unordered_flat_map::find inside
# coroutines at /O2 (BACKLOG-266). Used by CI msvc-release and local VS 2026 machines:
#   VCPKG_OVERLAY_TRIPLETS=<repo>/cmake/vcpkg-triplets/msvc-14.44
set(VCPKG_TARGET_ARCHITECTURE x64)
set(VCPKG_CRT_LINKAGE dynamic)
set(VCPKG_LIBRARY_LINKAGE dynamic)
set(VCPKG_PLATFORM_TOOLSET v143)
set(VCPKG_PLATFORM_TOOLSET_VERSION 14.44)
