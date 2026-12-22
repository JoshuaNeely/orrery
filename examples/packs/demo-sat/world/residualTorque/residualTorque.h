#pragma once
#include <Eigen/Dense>
#include "architecture/_GeneralModuleFiles/sys_model.h"
#include "simulation/dynamics/_GeneralModuleFiles/dynamicEffector.h"
#include "simulation/dynamics/_GeneralModuleFiles/stateData.h"

/*! A constant body-frame torque about the hub's centre of mass: a residual disturbance. */
class ResidualTorque : public SysModel, public DynamicEffector {
public:
    void Reset(uint64_t CurrentSimNanos) override {}
    void UpdateState(uint64_t CurrentSimNanos) override {}
    void linkInStates(DynParamManager& states) override {}
    void computeForceTorque(double integTime, double timeStep) override;
    double torque_B[3] = {0.0, 0.0, 0.0};  //!< [N m] body-frame torque
};
