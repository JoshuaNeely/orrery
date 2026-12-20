#include "residualTorque.h"

void ResidualTorque::computeForceTorque(double integTime, double timeStep) {
    this->torqueExternalPntB_B = Eigen::Vector3d(this->torque_B[0], this->torque_B[1], this->torque_B[2]);
}
