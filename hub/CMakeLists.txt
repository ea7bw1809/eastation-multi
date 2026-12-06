# EA Station Multi - ea-sdrhub y módulo SoapySDR "eahub"
cmake_minimum_required(VERSION 3.13)
project(eastation_hub CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
set(CMAKE_CXX_FLAGS_RELEASE "-O3 -ffast-math")

find_package(SoapySDR 0.8 REQUIRED CONFIG)
find_package(Threads REQUIRED)

# Programa que abre el SXceiver y lo reparte
add_executable(ea-sdrhub sdrhub/main.cpp)
target_link_libraries(ea-sdrhub SoapySDR Threads::Threads rt)
install(TARGETS ea-sdrhub RUNTIME DESTINATION bin)

# Módulo que el motor TETRA abre con device = "driver=eahub"
# EAHUB_MODULE_DIR: carpeta de módulos donde SoapySDR busca (la misma que el driver del SXceiver)
if(EAHUB_MODULE_DIR)
  SOAPY_SDR_MODULE_UTIL(TARGET eaHubSupport SOURCES soapy_eahub/EAHubDevice.cpp LIBRARIES rt
                        DESTINATION ${EAHUB_MODULE_DIR})
else()
  SOAPY_SDR_MODULE_UTIL(TARGET eaHubSupport SOURCES soapy_eahub/EAHubDevice.cpp LIBRARIES rt)
endif()

# Solo para pruebas en un PC: SDR simulado ("driver=simsx")
option(EAHUB_TESTS "Compilar el SDR simulado de pruebas" OFF)
if(EAHUB_TESTS)
  SOAPY_SDR_MODULE_UTIL(TARGET simSxSupport SOURCES test/SimSx.cpp LIBRARIES rt)
  add_executable(tetra-client test/tetra_client.cpp)
  target_link_libraries(tetra-client SoapySDR)
endif()
